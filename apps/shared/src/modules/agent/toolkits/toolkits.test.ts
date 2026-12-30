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
// TOOLKIT TESTS — the agent never writes over the user's work and a Stop stops,
// the user says yes first, secrets stay out of the model, deploy_app keeps its
// version, check_app fails a broken app and builds in a preview it leases,
// Auto stops only its own runs, and use_app keeps one page per app for the turn
// and asks before it acts on it
// =============================================================================

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import { test, type TestContext } from 'node:test';

import type { Question, RocketRideClient } from 'rocketride';
import { CachedVfs } from 'shell';
import type { ChatAskAnswer, ChatAskCard, ChatAsking, ChatMessage } from 'shell';
import type { ConsoleRow, WatchStatus } from '../../../tools/appdev/types';
import { sha256Hex } from '../../vfs/hash';
import { isReferencePath } from '../../vfs/referenceTree';
import { StaleVersionError, StaleWriteError, StagedFileSystem } from '../../vfs/stagedFileSystem';
import { envFileKind, isEnvFile } from '../../vfs/envFiles';
import type { IVirtualFileSystem, IWorkspaceFileSystem, VfsEntry } from '../../vfs/vfsTypes';
import { AgentSession } from '../agent';
import { grantsFrom, PageGoneError, setAgentHost, type AgentDevSession, type AgentHost, type AppPage, type ApprovalPrefs, type ApprovalSettings, type BootApproval, type BootConfirm, type EditorControl, type Grant, type OutlineLine, type PageAction, type PageUse, type PreviewApp, type PreviewLease, type UserView } from '../host';
import { BROWSER_GUIDES } from '../browserGuides.generated';
import { BUILDER_PROMPTS, CORE_PROMPT } from '../prompts';
import { CheckRecord, runAgent, type CarriedWork } from '../run';
import { UserTime, type AgentTool } from '../tools';
import type { ModelRequest } from '../model';
import type { RunRecord } from '../turn';
import { runLoop } from '../wave/loop';
import { peek } from '../wave/memory';
import { done, plan, resultsIn, scriptedModel, type Reply, type ScriptedModel, notesIn, type Step } from '../wave/scripted';
import { openSession } from '../wave/session';
import { SUMMARY_BUDGET } from '../wave/summary';
import { AppCheckToolkit, reportPassed, reportVerdict, typesNote, type AppCheckOptions, type CheckReport, type MarkerInfo, type MarkerSource } from './appCheck';
import { Approvals } from './approval';
import { AppToolkit } from './appTools';
import { AppUseToolkit, USE_APP_TOOL } from './appUse';
import { AskUserToolkit } from './askUser';
import { SampleToolkit, deleteSamples } from './sample';
import { isJsonObject, redactSecrets, redactText, type ChoiceFn, type JsonObject } from './common';
import { AGENT_ORIGIN, agentMarkedUnder, FILE_URL_SECONDS, FilesystemTools, markAgentPath, markBuildWrite, onBootCard } from './filesystem';
import { FindModelToolkit } from './findModel';
import { InventoryToolkit } from './inventory';
import { GENERATE_MEDIA_TOOL, GENERATIONS_UNASKED_PER_TURN } from './media';
import { validateNote, validateSaved } from './pipelineValidate';
import { TRACE_MARK, requestTrace, tracedWires } from './runTrace';
import { NODE_TEMPLATES } from './nodeTemplates.generated';
import { NodeToolkit } from './nodeTools';
import { RocketRideClientToolkit, RunLedger, runRole } from './rocketrideClient';
import { ShowViewToolkit } from './showView';

/** An in-memory IWorkspaceFileSystem. Each write or delete counts one version of its path, as the staged view's do; a test that sets `files` directly changes content without a version, the way another browser tab would. */
class MemoryWorkspace implements IWorkspaceFileSystem {
	readonly files: Map<string, string>;
	/** Every write and delete, in order. */
	readonly log: string[] = [];
	/** Refuses a path, as the app's view refuses `.rocketride/`; every mutation runs it first. */
	assertWritable?: (path: string) => void;
	/** Each dirty path, with the unsaved buffer reads see (none: reads see the stored text). */
	private readonly dirty = new Map<string, string | undefined>();
	private readonly versions = new Map<string, number>();
	private readonly writers = new Map<string, string>();

	constructor(files: Record<string, string>, dirty: string[] = []) {
		this.files = new Map(Object.entries(files));
		for (const path of dirty) this.dirty.set(path, undefined);
	}

	async list(dir: string): Promise<{ name: string; type: 'file' | 'dir' }[]> {
		const base = dir.replace(/\/+$/, '');
		const prefix = base ? `${base}/` : '';
		return this.listEntries().flatMap(({ path, type }) => (path.startsWith(prefix) && !path.slice(prefix.length).includes('/') ? [{ name: path.slice(prefix.length), type }] : []));
	}

	async read(path: string): Promise<unknown> {
		const buffer = this.dirty.get(path);
		if (buffer !== undefined) return buffer;
		if (!this.files.has(path)) throw new Error(`No such file: ${path}`);
		return this.files.get(path);
	}

	async readVersioned(path: string, opts: { stored?: boolean } = {}): Promise<{ content: unknown; version: number }> {
		const version = this.version(path);
		return { content: opts.stored ? this.files.get(path) : await this.read(path), version };
	}

	listEntries(): VfsEntry[] {
		const folders = [...this.files.keys()].flatMap((path) =>
			path
				.split('/')
				.slice(0, -1)
				.map((_, i, parts) => parts.slice(0, i + 1).join('/'))
		);
		return [...new Set([...folders, ...this.files.keys()])].sort().map((path) => ({ path, type: this.files.has(path) ? 'file' : 'dir' }));
	}

	entryType(path: string): 'file' | 'dir' | null {
		if (this.files.has(path)) return 'file';
		return path === '' || [...this.files.keys()].some((p) => p.startsWith(`${path}/`)) ? 'dir' : null;
	}

	async write(path: string, content: unknown, origin?: string, expect?: number): Promise<void> {
		this.assertWritable?.(path);
		if (expect !== undefined && expect !== this.version(path)) throw new StaleVersionError(path, { expected: expect, actual: this.version(path), lastWriter: this.lastWriter(path) });
		if (typeof content !== 'string') throw new Error(`The memory workspace holds text only: ${path}`);
		this.bump(path, origin);
		this.files.set(path, content);
		this.log.push(`write ${path}`);
	}

	async delete(path: string, origin?: string, anchor?: string): Promise<void> {
		this.assertWritable?.(path);
		if (!this.files.has(path)) throw new Error(`No such file: ${path}`);
		if (anchor !== undefined && (await sha256Hex(this.files.get(path) ?? '')) !== anchor) throw new StaleWriteError(path);
		this.bump(path, origin);
		this.files.delete(path);
		this.log.push(`delete ${path}`);
	}

	/** Marks a path dirty, with the buffer reads then see, or clean, the way an editor overlay flips. */
	setDirty(path: string, dirty: boolean, buffer?: string): void {
		if (dirty) this.dirty.set(path, buffer);
		else this.dirty.delete(path);
	}

	readMany = async (paths: string[]): Promise<Record<string, unknown>> => Object.fromEntries(paths.filter((path) => this.files.has(path)).map((path) => [path, this.files.get(path)]));
	stat = async (path: string): Promise<'file' | 'dir' | null> => this.entryType(path);
	cachedContent = (path: string): unknown => this.files.get(path);
	peekBase = (path: string): Promise<unknown> => this.read(path);
	version = (path: string): number => this.versions.get(path) ?? 0;
	lastWriter = (path: string): string | undefined => this.writers.get(path);
	isDirty = (path: string): boolean => this.dirty.has(path);
	dirtyPaths = (): Set<string> => new Set(this.dirty.keys());
	// no test here moves a file or makes an empty folder, and a map has no cache to keep warm or anyone to tell
	rename = (): Promise<void> => Promise.reject(new Error('The memory workspace does not model moves.'));
	mkdir = (): Promise<void> => Promise.reject(new Error('The memory workspace does not model empty folders.'));
	refresh = async (): Promise<void> => undefined;
	upsert = (): void => undefined;
	prime = (): void => undefined;
	invalidate = (): void => undefined;
	registerOverlay = (): (() => void) => () => undefined;
	subscribe = (): (() => void) => () => undefined;
	notify = (): void => undefined;

	private bump(path: string, origin?: string): void {
		this.versions.set(path, this.version(path) + 1);
		if (origin) this.writers.set(path, origin);
	}
}

/** A workspace with one app, `a-ui`, whose manifest id is `acme.a`, named Alpha. */
const ALPHA = { 'apps/a-ui/package.json': JSON.stringify({ name: 'x', appManifest: { id: 'acme.a', name: 'Alpha' } }) };

/** A workspace pipeline the agent runs with use({ filepath: 'pipelines/chat.pipe' }). */
const CHAT_PIPE = { 'pipelines/chat.pipe': JSON.stringify({ schema: 2, components: [] }) };

/** A control id as the server mints one (`=control/` and 32 lowercase hex): `hex`, padded with zeros. */
const controlId = (hex: string): string => `=control/${hex.padEnd(32, '0')}`;

/** What the developer id read answers for an organization with one: ALPHA's app is then `dev7.a` on the rail. */
const DEVELOPER = { developerId: 'dev7', stripeAccountId: null, stripeAccountStatus: 'none' };

/** The daybook app; Monaco holds its one source file. */
const DAYBOOK = { 'apps/daybook-ui/package.json': JSON.stringify({ appManifest: { id: 'daybook', name: 'Daybook' } }), 'apps/daybook-ui/src/App.tsx': 'export default function App() { return null; }' };

/** A lease that failed, as when a test has no preview. */
const NO_PREVIEW: PreviewLease = { ok: false, why: 'no preview in this test' };

/** A lease of `session`, held by the check; `release` hears its end. */
const lent = (session: AgentDevSession, release: () => void = () => undefined): PreviewLease => ({ ok: true, session, release });

/** An agent host over `vfs`, whose previews never start; `extra` adds or replaces its parts. */
const hostFor = (vfs: IWorkspaceFileSystem, extra: Partial<AgentHost> = {}): AgentHost => ({ vfs, scaffoldApp: async () => ({ appId: 'x', folder: 'x-ui' }), packApp: async () => new Uint8Array([1, 2, 3]), devSession: () => null, leasePreview: async () => NO_PREVIEW, ...extra });

/** An app page that answers each use from `script` and each lend with `lease`, and records what each use was given and how many lends it made. */
function fakePage(script: (actions: readonly PageAction[], signal: AbortSignal) => Promise<PageUse> = async () => ({ outcomes: [], outline: [], problems: [] }), lease: PreviewLease = NO_PREVIEW): AppPage & { uses: Array<{ actions: readonly PageAction[]; signal: AbortSignal }>; lends: number } {
	const uses: Array<{ actions: readonly PageAction[]; signal: AbortSignal }> = [];
	const page = {
		uses,
		lends: 0,
		use: (actions: readonly PageAction[], signal: AbortSignal) => {
			uses.push({ actions, signal });
			return script(actions, signal);
		},
		lend: async () => {
			page.lends += 1;
			return lease;
		},
	};
	return page;
}

/** A host's openAppPage that answers each open a tick later, so calls can race for it, with the next of `answers` (the last repeats), and keeps what each open was given. */
function opener(...answers: Array<AppPage | Error>): { open: NonNullable<AgentHost['openAppPage']>; opened: Array<{ app: PreviewApp; lifetime: AbortSignal; confirm?: BootConfirm }> } {
	const opened: Array<{ app: PreviewApp; lifetime: AbortSignal; confirm?: BootConfirm }> = [];
	const open: NonNullable<AgentHost['openAppPage']> = async (app, { lifetime, confirm }) => {
		opened.push({ app, lifetime, confirm });
		const answer = (answers.length > 1 ? answers.shift() : answers[0]) as AppPage | Error;
		await new Promise((resolve) => setTimeout(resolve, 1));
		if (answer instanceof Error) throw answer;
		return answer;
	};
	return { open, opened };
}

/** use_app for one turn over `host`; `end()` ends the turn. */
function appUseFor(host: AgentHost, opts: { callLimitMs?: number; hide?: (text: string) => string } = {}): { toolkit: AppUseToolkit; end(): void } {
	const ended = new AbortController();
	const toolkit = new AppUseToolkit(host, { ended: ended.signal, conversationId: 'conv-1', hide: opts.hide ?? ((text) => text), callLimitMs: opts.callLimitMs });
	return { toolkit, end: () => ended.abort() };
}

/** A tool, and its call as the loop makes it: prepared, let through by `approvals` (every act, without them), then run. */
function toolOf(toolkit: { tools(): AgentTool[] }, name: string, approvals?: Approvals): { tool: AgentTool; execute(args: Record<string, unknown>): Promise<string> } {
	const tool = toolkit.tools().find((t) => t.name === name);
	assert.ok(tool, `${name} is mounted`);
	return {
		tool,
		execute: async (args) => {
			const step = await tool.prepare(args);
			const work = step.act && approvals ? await approvals.approve(step.act, () => step.run()) : () => step.run();
			return work();
		},
	};
}

/** Moves the mocked clock on `stepMs` at a time, at most `maxSteps` times, until `call` settles; false when it never does. */
async function settles(t: TestContext, call: Promise<unknown>, stepMs: number, maxSteps: number): Promise<boolean> {
	let ended = false;
	call.then(
		() => (ended = true),
		() => (ended = true)
	);
	for (let i = 0; i < maxSteps && !ended; i++) {
		await new Promise((resolve) => setImmediate(resolve));
		t.mock.timers.tick(stepMs);
	}
	return ended;
}

/** One toolkit per workspace, so reads carry over between calls as they do within one run. */
const toolkits = new WeakMap<MemoryWorkspace, FilesystemTools>();

/** Runs one file tool on `ws`. The result passes through redactText, as the loop's do, so this is what the model sees. */
async function run(ws: MemoryWorkspace, tool: string, args: Record<string, unknown>): Promise<string> {
	if (!toolkits.has(ws)) toolkits.set(ws, new FilesystemTools(ws));
	return redactText(await toolOf(toolkits.get(ws) as FilesystemTools, tool).execute(args));
}

/** Opens an editor with unsaved typing. Its save writes the buffer at the version it loaded, as the Monaco tab does. */
function dirtyEditor(ws: MemoryWorkspace, path: string, buffer: string): EditorControl & { did: string[] } {
	const loaded = ws.version(path);
	ws.setDirty(path, true, buffer);
	const did: string[] = [];
	return {
		did,
		save: async () => {
			did.push('save');
			await ws.write(path, buffer, 'editor', loaded);
			ws.setDirty(path, false);
		},
		discard: async () => {
			did.push('discard');
			ws.setDirty(path, false);
		},
	};
}

/** A client that answers each method, by its dotted name, from a table (a function answers from the params) and records every call. A method called without its object throws, as a real one does. */
function scriptedClient(answers: Record<string, unknown>): { client: RocketRideClient; calls: Array<[method: string, params: unknown[]]> } {
	const calls: Array<[method: string, params: unknown[]]> = [];
	const root: Record<string, unknown> = {};
	for (const [method, answer] of Object.entries(answers)) {
		const [first, second] = method.split('.');
		const holder = (second === undefined ? root : (root[first] ??= {})) as Record<string, unknown>;
		holder[second ?? first] = async function (this: unknown, ...params: unknown[]) {
			if (this !== holder) throw new Error(`${method} was called without its object`);
			calls.push([method, params]);
			return typeof answer === 'function' ? answer(...params) : answer;
		};
	}
	return { client: root as unknown as RocketRideClient, calls };
}

/** A chat ask that answers each card in turn from `answers` (an answer still to come is a promise); past the end, 'deny'. */
function fakeAsk(answers: Array<ChatAskAnswer | Promise<ChatAskAnswer>>): { ask: (card: ChatAskCard) => ChatAsking; cards: ChatAskCard[] } {
	const cards: ChatAskCard[] = [];
	const ask = (card: ChatAskCard): ChatAsking => {
		cards.push(card);
		return { answer: Promise.resolve(answers.shift() ?? 'deny'), approve: () => undefined };
	};
	return { ask, cards };
}

/** Approval settings in `mode` with the `on` grants on; every grant the run turns on is recorded. */
function fakeSettings(mode: ApprovalPrefs['mode'] = 'ask', on: readonly Grant[] = []): ApprovalSettings & { granted: Grant[] } {
	const granted: Grant[] = [];
	return { read: () => ({ mode, grants: grantsFrom((grant) => on.includes(grant)) }), subscribe: () => () => undefined, grant: (kind) => granted.push(kind), granted };
}

/** One run's approvals over a client, in the ALPHA workspace; with no `ask`, every card is denied. */
function approvalsFor(client: RocketRideClient | null, ask = fakeAsk([]).ask, settings?: ApprovalSettings): Approvals {
	return new Approvals({ client: () => client, vfs: new MemoryWorkspace(ALPHA), ask, settings, signal: new AbortController().signal });
}

/** The rocketride_client tool over a client, let through by a run's approvals: the user approves every card unless `ask` says otherwise. */
function clientTool(client: RocketRideClient, ask: (card: ChatAskCard) => ChatAsking = () => ({ answer: Promise.resolve('approve'), approve: () => undefined }), settings?: ApprovalSettings, vfs = new MemoryWorkspace({})): ReturnType<typeof toolOf> {
	const approvals = approvalsFor(client, ask, settings);
	return toolOf(new RocketRideClientToolkit(approvals.client, vfs), 'rocketride_client', approvals);
}

/** Runs one agent turn as the Agent tab does, minus the browser: the chat's cards go to `ask`, the unsaved-changes dialog to `choose`. */
async function agentTurn(ws: MemoryWorkspace, model: ScriptedModel, opts: { client?: RocketRideClient; history?: ChatMessage[]; dev?: AgentDevSession; queued?: string[]; ask?: (card: ChatAskCard) => ChatAsking; signal?: AbortSignal; choose?: ChoiceFn; editors?: Record<string, EditorControl>; openAppPage?: AgentHost['openAppPage'] } = {}): Promise<Array<{ type: string; text: string }>> {
	const { editors, openAppPage } = opts;
	const host = hostFor(ws, { devSession: () => opts.dev ?? null, leasePreview: async () => (opts.dev ? lent(opts.dev) : NO_PREVIEW), ...(editors ? { editor: (path: string) => editors[path] ?? null } : {}), ...(openAppPage ? { openAppPage } : {}) });
	const chunks: Array<{ type: string; text: string }> = [];
	const queued = [...(opts.queued ?? [])];
	const options = { history: opts.history ?? [], prompts: BUILDER_PROMPTS, chatModel: model, signal: opts.signal ?? new AbortController().signal, takeQueued: () => queued.splice(0), ask: opts.ask };
	await runAgent('Describe and tidy the leak pipeline.', (type, text) => chunks.push({ type, text }), options, { host, client: () => opts.client ?? null, markers: async () => null, choose: opts.choose });
	return chunks;
}

test("the workspace map shows a .pipe document with its format marker, which the server refuses a pipeline without", () => {
	const map = BUILDER_PROMPTS.workspaceMap;
	// The marker is the first member of the document the map describes, and the map says to keep it
	assert.match(map, /\.pipe is one JSON\s+document: \{ "schema": 2, "components"/);
	assert.match(map, /"schema": 2 is the format marker/);
});

// =============================================================================
// THE USER'S WORK — read before edit, unsaved changes, the save race, Stop, long reads
// =============================================================================

test('edit_file and write_file refuse a file not read, or changed since it was read, until it is read again', async () => {
	const rows: Array<[name: string, tool: string, args: Record<string, unknown>, changed: boolean, message: RegExp]> = [
		['edit, unread', 'edit_file', { path: 'a.ts', oldString: 'a', newString: 'b' }, false, /read a\.ts first/],
		['write, unread', 'write_file', { path: 'a.ts', content: 'new' }, false, /read a\.ts first/],
		['write, changed since read', 'write_file', { path: 'a.ts', content: 'new' }, true, /a\.ts changed since you read it/],
		['edit, changed since read, anchor gone', 'edit_file', { path: 'a.ts', oldString: '1', newString: '3' }, true, /a\.ts changed since you read it/],
	];
	for (const [name, tool, args, changed, message] of rows) {
		const ws = new MemoryWorkspace({ 'a.ts': 'a = 1' });
		if (changed) {
			await run(ws, 'read_file', { path: 'a.ts' });
			ws.files.set('a.ts', 'a = 2');
		}
		await assert.rejects(run(ws, tool, args), message, name);
		assert.deepEqual(ws.log, [], `${name}: nothing written`);
	}

	// step: once read again, the edit lands on the current content
	const ws = new MemoryWorkspace({ 'a.ts': 'a = 1' });
	await run(ws, 'read_file', { path: 'a.ts' });
	ws.files.set('a.ts', 'a = 2');
	await run(ws, 'read_file', { path: 'a.ts' });
	await run(ws, 'edit_file', { path: 'a.ts', oldString: 'a', newString: 'b' });
	assert.equal(ws.files.get('a.ts'), 'b = 2');
});

test('a dirty file is refused when no editor can save it, and Save mine first saves before the edit lands on top', async () => {
	const ws = new MemoryWorkspace({ 'a.ts': 'a = 1' }, ['a.ts']);
	await run(ws, 'read_file', { path: 'a.ts' });
	await assert.rejects(run(ws, 'edit_file', { path: 'a.ts', oldString: 'a', newString: 'b' }), /a\.ts has unsaved editor changes/);
	await assert.rejects(run(ws, 'write_file', { path: 'a.ts', content: 'b' }), /a\.ts has unsaved editor changes/);
	assert.deepEqual(ws.log, []);

	const saved = new MemoryWorkspace({ 'a.ts': 'title = 1;\n' });
	const editor = dirtyEditor(saved, 'a.ts', 'title = 1;\nmine = 2;\n');
	const tools = new FilesystemTools(saved, undefined, { choose: async () => 'save', editor: () => editor });
	await toolOf(tools, 'read_file').execute({ path: 'a.ts' });
	await toolOf(tools, 'edit_file').execute({ path: 'a.ts', oldString: 'title = 1', newString: 'title = 3' });
	assert.deepEqual(editor.did, ['save']);
	assert.equal(saved.files.get('a.ts'), 'title = 3;\nmine = 2;\n', 'both the user and the agent kept their change');
});

test("a user's save that lands while the agent edits is kept, and the agent is told to read again", async () => {
	const store = new MemoryWorkspace({ 'apps/a.ts': 'const a = 1;' });
	const vfs = new StagedFileSystem(new CachedVfs(store), null, { writeThrough: true });
	const tools = new FilesystemTools(vfs);
	await toolOf(tools, 'read_file').execute({ path: 'apps/a.ts' });
	// step: the user saves in the gap between the edit's read of the file and its write
	const original = vfs.readVersioned.bind(vfs);
	vfs.readVersioned = async (path) => {
		const value = await original(path);
		vfs.readVersioned = original;
		await vfs.write('apps/a.ts', 'const a = 100;', 'editor');
		return value;
	};
	await assert.rejects(toolOf(tools, 'edit_file').execute({ path: 'apps/a.ts', oldString: '1', newString: '2' }), /^RefusedError: edit_file refused: apps\/a\.ts changed since you read it .*Read it again/);
	assert.equal(store.files.get('apps/a.ts'), 'const a = 100;');
});

test('a run the user stops closes its open unsaved-changes question as Keep mine at once', async () => {
	const ws = new MemoryWorkspace({ 'a.ts': 'a = 1' });
	const editor = dirtyEditor(ws, 'a.ts', 'a = 1 // mine');
	const stop = new AbortController();
	let closedAtStop = false;
	const choose: ChoiceFn = (_title, _message, signal) =>
		new Promise((resolve) => {
			signal?.addEventListener('abort', () => resolve('keep'));
			// step: the user presses Stop while the dialog is open; it closes then, not once the loop has wound down
			stop.abort();
			closedAtStop = signal?.aborted === true;
		});
	const model = scriptedModel([plan(['read_file', { path: 'a.ts' }]), plan(['edit_file', { path: 'a.ts', oldString: '1', newString: '2' }]), done('never asked')]);
	await agentTurn(ws, model, { choose, editors: { 'a.ts': editor }, signal: stop.signal });
	assert.equal(closedAtStop, true, 'the question closed the moment the run was stopped');
	assert.deepEqual([ws.files.get('a.ts'), ws.log, editor.did], ['a = 1', [], []], 'nothing was written, saved or discarded');
});

test('a read is shown as whole lines under its line header: a .pipe as its text, a long file a page at a time that reading on walks without a gap, and a memory reference to the read copies the file exactly', async () => {
	const pipe = JSON.stringify({ schema: 2, components: Array.from({ length: 6 }, (_, i) => ({ id: `extract_${i}`, provider: 'rocketride.extract_data', config: { fields: [`field_${i}a`, `field_${i}b`], prompt: `Extract the fields of invoice section ${i}.` } })) }, null, 1);
	const lines = Array.from({ length: 300 }, (_, i) => `${i + 1}: ${'word '.repeat(i % 40)}`);
	const ws = new MemoryWorkspace({ 'pipelines/extract.pipe': pipe, 'notes/long.md': lines.join('\n') });
	const pages: string[] = [];
	// The model reads on from each page's offset, then copies the first, whole read by reference.
	const step = (request: ModelRequest): Reply => {
		const results = resultsIn(request);
		const last = results.at(-1);
		if (last?.tool === 'write_file') return done('Copied.');
		pages.push(last?.summary ?? '');
		const next = /\n\[Read on with offset=(\d+)\.\]$/.exec(last?.summary ?? '');
		if (next) return plan(['read_file', { path: 'notes/long.md', offset: Number(next[1]) }]);
		return plan(['write_file', { path: 'notes/copy.md', content: `{{memory.ref:${results[1].key}}}` }]);
	};
	const model = scriptedModel([plan(['read_file', { path: 'pipelines/extract.pipe' }], ['read_file', { path: 'notes/long.md' }]), ...Array.from({ length: 40 }, () => step)]);
	await agentTurn(ws, model);

	const shownPipe = resultsIn(model.asked[1])[0].summary ?? '';
	assert.equal(shownPipe.slice(shownPipe.indexOf('\n') + 1), pipe, 'the model sees the .pipe as its text, every field in it');
	assert.ok(pages.length > 1, 'the long file took more than one read');
	const seen = pages.flatMap((page) => page.split('\n').slice(1, /\n\[Read on with offset=\d+\.\]$/.test(page) ? -1 : undefined));
	assert.deepEqual(seen, lines, 'the pages together hold every line whole, once, in order');
	assert.equal(ws.files.get('notes/copy.md'), lines.join('\n'), 'the copy holds the whole file, not the first page');
	assert.equal(await run(ws, 'read_file', { path: 'pipelines/extract.pipe', offset: null, limit: null }), await run(ws, 'read_file', { path: 'pipelines/extract.pipe' }), 'a null offset and limit read the whole file');
});

test('a whole read of a long Markdown file is shown as its sections with line ranges, and each range reads from its heading', async () => {
	const prose = (n: number) => Array.from({ length: n }, (_, i) => `${'some prose '.repeat(20)}${i}`);
	const lines = ['# Guide', ...prose(10), '## Setup', ...prose(20), '## Usage', '### Basics', '```sh', '# not a heading', '```', ...prose(20), '### Advanced', ...prose(20)];
	const at = (heading: string) => lines.indexOf(heading) + 1;
	const ws = new MemoryWorkspace({ 'docs/guide.md': lines.join('\n') });
	const sectionsIn = (request: ModelRequest): string[][] =>
		(resultsIn(request)[0].summary ?? '')
			.split('\n')
			.slice(1, -1)
			.map((row) => /^(\d+)-(\d+) (.+)$/.exec(row)?.slice(1) ?? [row]);
	const readEach = (request: ModelRequest): Reply => plan(...sectionsIn(request).map(([from, to]): [string, Record<string, unknown>] => ['read_file', { path: 'docs/guide.md', offset: Number(from), limit: Number(to) - Number(from) + 1 }]));
	const model = scriptedModel([plan(['read_file', { path: 'docs/guide.md' }]), readEach, done('Read.')]);
	await agentTurn(ws, model);

	const sections = sectionsIn(model.asked[1]);
	const end = lines.length;
	assert.deepEqual(sections, [
		['1', `${end}`, '# Guide'],
		[`${at('## Setup')}`, `${at('## Usage') - 1}`, '## Setup'],
		[`${at('## Usage')}`, `${end}`, '## Usage'],
		[`${at('### Basics')}`, `${at('### Advanced') - 1}`, '### Basics'],
		[`${at('### Advanced')}`, `${end}`, '### Advanced'],
	]);
	const pages = resultsIn(model.asked[2]).slice(1);
	sections.forEach(([, , heading], i) => assert.equal(pages[i]?.summary?.split('\n')[1], heading, `${heading} reads from its heading`));
});

// =============================================================================
// THE USER SAYS YES FIRST
// =============================================================================

/** A version row of an app, as `listDeployments` returns it: built and private unless told otherwise. */
const row = (registryVersion: number, buildStatus = 'ok', state = 'private') => ({ registryVersion, buildStatus, state });

test('publish_app and delete_file name their exact act, and only an approved one acts', async () => {
	const publish = { app: 'a-ui', target: 'public' };
	const { client, calls } = scriptedClient({ developerStatus: DEVELOPER, listDeployments: [row(4, 'ok', 'ready')], publishApp: { publish: {} } });
	const free = new AppToolkit(() => client, hostFor(new MemoryWorkspace(ALPHA)));
	const step = await toolOf(free, 'publish_app').tool.prepare(publish);
	// the rail names the app by its registry id: the manifest's slug in the organization's developer namespace
	assert.deepEqual(step.act, { name: 'publishApp', params: ['dev7.a', 4, '@public'] });
	assert.deepEqual((await toolOf(free, 'publish_app').tool.prepare({ ...publish, app: 'apps/a-ui' })).act, step.act, 'the apps/<folder> spelling names the same app');
	assert.deepEqual((await toolOf(free, 'publish_app').tool.prepare({ ...publish, target: 'team', team: 'Staging' })).act, { name: 'publishApp', params: ['dev7.a', 4, '@Staging'] }, 'a team is @<name>, the spelling the server takes');
	assert.ok(
		calls.filter(([method]) => method === 'listDeployments').every(([, params]) => params[0] === 'dev7.a'),
		'the versions are listed under the registry id'
	);

	// through a run's approvals the publish reaches the client only by the checked view, so its act must match its call
	const publishWith = (answer: ChatAskAnswer) => {
		const approvals = approvalsFor(client, fakeAsk([answer]).ask);
		return toolOf(new AppToolkit(approvals.client, hostFor(new MemoryWorkspace(ALPHA))), 'publish_app', approvals).execute(publish);
	};
	await assert.rejects(publishWith('deny'), /declined/);
	await publishWith('approve');
	assert.equal(calls.filter(([method]) => method === 'publishApp').length, 1, 'only the approved publish reached the client');

	const ws = new MemoryWorkspace({ 'apps/a-ui/a.ts': 'a' });
	const remove = (answer: ChatAskAnswer) => toolOf(new FilesystemTools(ws), 'delete_file', approvalsFor(null, fakeAsk([answer]).ask)).execute({ path: 'apps/a-ui/a.ts' });
	await assert.rejects(remove('deny'), /declined/);
	assert.deepEqual(ws.log, [], 'a denied delete deletes nothing');
	await remove('approve');
	assert.equal(ws.files.has('apps/a-ui/a.ts'), false);
});

test('the file-delete grant lets a file delete run with no card, but a folder delete still asks and offers no Always allow', async () => {
	const ws = new MemoryWorkspace({ 'apps/a-ui/a.ts': 'a', 'apps/b-ui/b.ts': 'b' });
	const asked = fakeAsk(['deny']);
	const remove = (args: Record<string, unknown>) => toolOf(new FilesystemTools(ws), 'delete_file', approvalsFor(null, asked.ask, fakeSettings('ask', ['fileDeletes']))).execute(args);
	await remove({ path: 'apps/a-ui/a.ts' });
	assert.equal(asked.cards.length, 0, 'the grant skips the file card');
	await assert.rejects(remove({ path: 'apps/b-ui', recursive: true }), /declined/);
	assert.equal(asked.cards[0]?.alwaysLabel, undefined, 'the folder card offers no Always allow');
	assert.equal(ws.files.has('apps/b-ui/b.ts'), true, 'the denied folder delete deleted nothing');
});

test('an asked call runs only after Approve; Deny and Stop run nothing', async () => {
	const { client, calls } = scriptedClient({ 'deploy.remove': {} });
	const remove = (answer: ChatAskAnswer) => clientTool(client, fakeAsk([answer]).ask).execute({ method: 'deploy.remove', params: ['p1', 't1'] });
	await assert.rejects(remove('deny'), /declined/);
	await assert.rejects(remove('stopped'), /stopped the run/);
	assert.deepEqual(calls, [], 'a denied or stopped call never reached the client');
	await remove('approve');
	assert.equal(calls.length, 1);
});

test('the cards of a published deployment name its audience in words: you, team <name> or everyone', async () => {
	const rows: Array<[method: string, params: unknown[]]> = [
		['deploy.remove', ['p1', '@me']],
		['deploy.enable', ['p1', '=team/t1']],
		['deploy.disable', ['p1', '@public']],
		['deploy.setSchedule', ['p1', 'cron_1', null, '=team/t1']],
		['deploy.pauseSchedule', ['p1', 'cron_1', '@me']],
		['deploy.resumeSchedule', ['p1', 'cron_1', '@Support']],
		['deploy.run', ['p1', 'webhook_1', '=team/t1']],
		['deploy.setSourceConfig', ['p1', 'webhook_1', '@public', { traceLevel: 'full' }]],
	];
	const { client, calls } = scriptedClient({ ...Object.fromEntries(rows.map(([method]) => [method, {}])), 'deploy.get': { pipelineName: 'Nightly digest' }, 'account.listTeams': [{ id: 't1', name: 'Support' }] });
	Object.assign(client, { getOrgId: () => 'o1' });
	const asked = fakeAsk([]);
	const tool = clientTool(client, asked.ask);
	for (const [method, params] of rows) await assert.rejects(tool.execute({ method, params }), /declined/, method);
	assert.ok(calls.every(([method]) => method === 'deploy.get' || method === 'account.listTeams'), 'every denied call stayed off the client');
	assert.deepEqual(
		asked.cards.map((card) => card.title),
		[
			'Remove Nightly digest from you',
			'Turn on Nightly digest for team Support',
			'Turn off Nightly digest for everyone',
			'Clear the schedule of Nightly digest (cron_1) for team Support',
			'Pause the schedule of Nightly digest (cron_1) for you',
			'Resume the schedule of Nightly digest (cron_1) for team Support',
			'Run Nightly digest (webhook_1) for team Support now',
			'Change tracing of Nightly digest (webhook_1) for everyone',
		]
	);
});

test('deploy.uses, the check before a publish, reads and changes nothing, so it runs with no card in Ask mode', async () => {
	const { client, calls } = scriptedClient({ 'deploy.uses': { uses: [], unavailable: [] } });
	const asked = fakeAsk([]);
	await clientTool(client, asked.ask, fakeSettings('ask')).execute({ method: 'deploy.uses', params: ['=team/t1', { projectId: 'p1', version: 3 }] }).catch((error: unknown) => error);
	assert.deepEqual({ cards: asked.cards.map((card) => card.title), calls }, { cards: [], calls: [['deploy.uses', ['=team/t1', { projectId: 'p1', version: 3 }]]] });
});

test('Always allow turns the grant on, and the checked client refuses an asked call nobody announced', async () => {
	const { client, calls } = scriptedClient({ 'deploy.setSchedule': {}, publishApp: { publish: {} } });
	const settings = fakeSettings();
	await clientTool(client, fakeAsk(['always']).ask, settings).execute({ method: 'deploy.setSchedule', params: ['p1', 'cron_1', null, 't1'] });
	assert.deepEqual(settings.granted, ['schedules']);

	const checked = approvalsFor(client).client() as unknown as { publishApp(...params: unknown[]): unknown };
	assert.throws(() => checked.publishApp('acme.a', 4, '@me'), /publishApp needs the user's OK/);
	assert.equal(calls.length, 1, 'the unannounced publish never reached the client');
});

test('a method with its own grant runs with no card in Ask mode while the grant is on, and asks, offering that grant, while it is off', async () => {
	const { client, calls } = scriptedClient({ 'database.query': { rows: [], affected_rows: 1 } });
	const query = { method: 'database.query', params: [{ token: 'tk_1', sql: 'DELETE FROM notes' }] };
	const granted = fakeAsk([]);
	await clientTool(client, granted.ask, fakeSettings('ask', ['sqlQueries'])).execute(query);
	assert.equal(granted.cards.length, 0, 'the sqlQueries grant skips the card');
	assert.equal(calls.length, 1);

	const asked = fakeAsk(['deny']);
	await assert.rejects(clientTool(client, asked.ask, fakeSettings('ask', ['schedules'])).execute(query), /declined/);
	assert.equal(asked.cards[0]?.alwaysLabel, 'Always allow running SQL on pipeline databases');
	assert.equal(calls.length, 1, 'another grant does not let the query through');
});

test('rocketride_client refuses every blocked method without reaching the client', async () => {
	const blocked = ['getApiKey', 'getAccountInfo', 'account.getProfile', 'connect', 'login', 'account.getEnv', 'account.getEnvironmentKeys', 'account.setEnv', 'account.createKey', 'billing.createCheckoutSession', 'billing.purchaseTopup', 'billing.createPortalSession', 'call', 'request', 'fsReadString', 'fsWriteString'];
	const { client, calls } = scriptedClient(Object.fromEntries(blocked.map((method) => [method, 'rr_fake_session'])));
	for (const method of blocked) await assert.rejects(clientTool(client).execute({ method }), /is blocked/, method);
	assert.deepEqual(calls, []);
});

test('rocketride_client refuses the stored environment variable methods, naming Agent Connections as where a secret lives', async () => {
	const stored = ['account.getEnvironmentKeys', 'account.getEnv', 'account.setEnv'];
	const { client, calls } = scriptedClient(Object.fromEntries(stored.map((method) => [method, {}])));
	for (const method of stored) {
		await assert.rejects(clientTool(client).execute({ method }), (err: Error) => {
			assert.match(err.message, /stored environment variables have been removed/, method);
			assert.match(err.message, /Settings › Agent Connections/, method);
			assert.doesNotMatch(err.message, /use account\.getEnvironmentKeys/, method);
			return true;
		});
	}
	assert.deepEqual(calls, []);
});

test('rocketride_client chat takes the question as JSON: an object, string entries in questions, or a plain string', async () => {
	const text = 'Which plan includes SSO?';
	const { client, calls } = scriptedClient({ chat: { answers: ['Enterprise'] } });
	const tool = clientTool(client);
	for (const question of [{ questions: [{ text }] }, { questions: [text] }, text]) {
		assert.match(await tool.execute({ method: 'chat', params: [{ token: 'tk_run_0001', question }] }), /Enterprise/, JSON.stringify(question));
	}
	assert.equal(calls.length, 3);
	for (const [, [options]] of calls) {
		const { token, question } = options as { token: string; question: Question };
		assert.equal(token, 'tk_run_0001');
		assert.deepEqual(question.toDict().questions, [{ text }]);
	}

	await assert.rejects(tool.execute({ method: 'chat', params: [{ token: 'tk_run_0001', question: 42 }] }), /\{"questions":\[\{"text":"\.\.\."\}\]\}/);
	assert.equal(calls.length, 3, 'a question with no usable shape never reached the client');
});

test('rocketride_client results hide secrets but keep a control id, the handle a run is reached by, wherever it rides as a token', async () => {
	const used = controlId('a5ed0001');
	const deployed = controlId('de910002');
	const listed = controlId('11570003');
	const { client } = scriptedClient({
		use: { token: used, pipeline: { components: [{ id: 'llm_1', config: { apikey: 'sk-fake-not-a-real-key', api_key: '${ROCKETRIDE_OPENAI_KEY}' } }] } },
		'deploy.run': { token: deployed, version: 3 },
		// a task row's token is a control id; a node's own token-named field holds a real secret
		getTasks: [
			{ token: listed, name: 'Digest' },
			{ token: 'tk-other-0003', name: 'Webhook', config: { auth_token: 'canary-auth-token-0004' } },
		],
	});
	const tool = toolOf(new RocketRideClientToolkit(() => client, new MemoryWorkspace(CHAT_PIPE)), 'rocketride_client');
	const shown = await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	assert.ok(shown.includes(used), 'use hands out its control id');
	assert.doesNotMatch(shown, /sk-fake-not-a-real-key/);
	assert.match(shown, /\$\{ROCKETRIDE_OPENAI_KEY\}/, 'a placeholder names a key without holding it');
	assert.ok((await tool.execute({ method: 'deploy.run', params: ['p1', 'webhook_1', 't1'] })).includes(deployed));
	const tasks = await tool.execute({ method: 'getTasks' });
	assert.ok(tasks.includes(listed) && redactText(tasks).includes(listed), "a task row's control id stays readable, in the result and past the loop's text redaction");
	assert.ok(!tasks.includes('tk-other-0003') && !tasks.includes('canary-auth-token-0004'), 'any other value under a token-named field stays hidden');
	assert.equal(redactText('{"token": "tk_run_0001"}'), '{"token": "[redacted]"}', 'a tk_ value is no longer kept: only a control id is a handle');
});

test('redactText hides a secret field in JSON written inside a JSON string, at any depth, and the text stays JSON', () => {
	const fields = { password: 'PW-1', apikey: 'say "hi" \\ there', note: 'kept', auth: { client_secret: 12345, max_token: '4096' }, last: 'kept too' };
	const hidden = { password: '[redacted]', apikey: '[redacted]', note: 'kept', auth: { client_secret: '[redacted]', max_token: '4096' }, last: 'kept too' };
	let text = JSON.stringify(fields);
	let expected = JSON.stringify(hidden);
	for (let depth = 0; depth <= 3; depth++) {
		assert.equal(redactText(text), expected, `depth ${depth}`);
		assert.equal(redactText(expected), expected, `depth ${depth}, already redacted`);
		// one string deeper, as an answer that quotes the question holds it
		text = JSON.stringify({ q: `typed: ${text}` });
		expected = JSON.stringify({ q: `typed: ${expected}` });
	}
	assert.equal(redactText('{\\"password\\": \\"${NAME}\\"}'), '{\\"password\\": \\"${NAME}\\"}', 'a placeholder stays');
});

test('redactText hides a nested secret field whose colon has a line break or a tab around it, at any depth', () => {
	const body = '{\n\t"password"\t:\n  "PW-1",\r\n "note": "kept"}';
	let text = body;
	let expected = body.replace('PW-1', '[redacted]');
	for (let depth = 0; depth <= 3; depth++) {
		assert.equal(redactText(text), expected, `depth ${depth}`);
		text = JSON.stringify({ q: text });
		expected = JSON.stringify({ q: expected });
	}
});

test('redactSecrets keeps a number under a token name, a count, and hides one under any other secret name', () => {
	const params = { max_token: 4096, password: 1234, auth_token: 'tk-1', client_secret: { max_token: 7 }, token: [1, { password: 2 }] };
	assert.deepEqual(redactSecrets(params), { max_token: 4096, password: '[redacted]', auth_token: '[redacted]', client_secret: { max_token: '[redacted]' }, token: [1, { password: '[redacted]' }] });
});

test('deploy.add with a filepath and deployTo sends the saved pipeline as the host packs it, in the one call; inline, unsaved or with no packer nothing is sent', async () => {
	const pipe = { name: 'Triage', project_id: 'triage', components: [] };
	const packed = { pipeline: { ...pipe, store: { readme: 'README.md' } }, data: new Uint8Array([1, 2]) };
	const filepath = 'pipelines/triage/triage.pipe';
	const deploy = async (options: Record<string, unknown>, dirty: string[] = [], pack: ((path: string) => Promise<typeof packed>) | null = async (path) => (assert.equal(path, filepath), packed)) => {
		const { client, calls } = scriptedClient({ 'deploy.add': { artifact: { version: 1 } } });
		const approvals = approvalsFor(client, () => ({ answer: Promise.resolve('approve'), approve: () => undefined }));
		const ws = new MemoryWorkspace({ [filepath]: JSON.stringify(pipe) }, dirty);
		const tool = toolOf(new RocketRideClientToolkit(approvals.client, ws, undefined, undefined, undefined, undefined, pack ?? undefined), 'rocketride_client', approvals);
		const error = await tool.execute({ method: 'deploy.add', params: [{ deployTo: '@me', ...options }] }).then(() => '', String);
		return { error, sent: calls.filter(([method]) => method === 'deploy.add').map(([, [sent]]) => sent) };
	};

	assert.deepEqual(await deploy({ filepath }), { error: '', sent: [{ deployTo: '@me', ...packed }] });

	for (const [refused, why] of [
		[await deploy({ pipeline: pipe }), /takes a pipeline saved in the workspace/],
		[await deploy({ filepath }, [filepath]), /Nothing was stored: .*unsaved changes/],
		[await deploy({ filepath }, [], null), /Nothing was stored: .*cannot pack/],
	] as const) {
		assert.match(refused.error, why);
		assert.equal(refused.sent.length, 0);
	}
});

test('rocketride_client returns a large result whole, as JSON, and cuts only a runaway one past 1,000,000 characters', async () => {
	const tasks = (n: number) => Array.from({ length: n }, (_, i) => ({ name: `task ${i}`, note: 'a scheduled summary of the morning mail' }));
	const large = await clientTool(scriptedClient({ getTasks: tasks(2_000) }).client).execute({ method: 'getTasks' });
	assert.ok(large.length > 32_000, `${large.length} chars`);
	assert.deepEqual(JSON.parse(large), tasks(2_000), 'nothing is cut, so a path peek can still parse it');
	const runaway = await clientTool(scriptedClient({ getTasks: tasks(20_000) }).client).execute({ method: 'getTasks' });
	assert.match(runaway, /\n\[TRUNCATED: showing first 1000000 of \d+ chars — ask for less, such as one item or a smaller page\]$/);
});

test('rocketride_client leaves the inline bytes of a media item in an answer out of its result, and keeps everything else the answer says', async () => {
	const bytes = 'iVBORw0KGgo'.repeat(40);
	const answer = { answer: [{ type: 'text', value: 'Here.' }, { type: 'image', value: { mimeType: 'image/png', data: bytes } }, { type: 'audio', value: { mimeType: 'audio/wav', path: '.tmp/2026-12/a.wav' } }], expectJson: false, tokens: null, stopReason: 'end_turn' };
	const shown = await clientTool(scriptedClient({ send: { answers: [answer] } }).client).execute({ method: 'send', params: [controlId('5e0d0001'), 'Make it.'] });
	assert.ok(!shown.includes(bytes), 'no bytes in the result');
	assert.match(shown, /440 characters of base64 left out/);
	assert.ok(shown.includes('image/png') && shown.includes('.tmp/2026-12/a.wav') && shown.includes('Here.'), 'the rest of the answer is as it came');
});

test("a run refused until the user allows its connections asks them through the conversation and is started once more when they allow it; cancelled, the model reads that nothing ran, and a second refusal is not asked again", async () => {
	const question = {
		subject: { kind: 'pipeline', publisherOrgId: 'o-1', publisher: 'me', name: 'chat', version: null },
		uses: [{ node: 'llm_1', type: 'anthropic', label: 'Anthropic', name: 'Claude', level: 'user', connectionId: 'c-1', settings: {}, platformNode: true, answerable: true, granted: false }],
	};
	const waiting = { node: 'llm_1', type: 'anthropic', label: 'Anthropic', name: 'Claude', reason: 'consent_needed', level: 'user', text: 'Claude (yours) has not been allowed for this agent' };
	const refusal = (): Error => Object.assign(new Error('Nodes cannot run on the connection they name'), { code: 'TASK_AUTH_REQUIRED', missing: [waiting], consent: question });
	/** A client whose use is refused `times` times, then starts the run; and the tool over it, answering each question with `answer`. */
	const over = (times: number, answer: boolean) => {
		let left = times;
		const started = controlId('c0de0001');
		const { client, calls } = scriptedClient({
			use: () => {
				if (left-- > 0) throw refusal();
				return { token: started };
			},
		});
		const asked: unknown[] = [];
		const tool = toolOf(new RocketRideClientToolkit(() => client, new MemoryWorkspace(CHAT_PIPE), undefined, undefined, async (q) => (asked.push(q), answer)), 'rocketride_client');
		return { tool, calls, asked, started };
	};
	const use = { method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] };

	// step: allowed, the call is made once more and its result is the run's
	const allowed = over(1, true);
	const shown = await allowed.tool.execute(use).catch((error: unknown) => String(error));
	assert.ok(shown.includes(allowed.started), shown);
	assert.deepEqual(allowed.asked, [question], 'the user is asked the question the refusal carried');
	assert.equal(allowed.calls.length, 2);

	// step: cancelled, nothing runs and the model is told so
	const cancelled = over(1, false);
	await assert.rejects(cancelled.tool.execute(use), { message: 'use failed: the user did not allow the run to use their connections, so nothing ran. Do not start it again unless they ask.' });
	assert.equal(cancelled.calls.length, 1);

	// step: refused again after the answer, the call fails as any refusal does, with no second question
	const again = over(2, true);
	await assert.rejects(again.tool.execute(use), { message: 'use failed: Nodes cannot run on the connection they name.' });
	assert.deepEqual([again.asked.length, again.calls.length], [1, 2]);
});

test('an asked call refused for consent is made once more through the checked client once the user allows it', async () => {
	const question = {
		subject: { kind: 'pipeline', publisherOrgId: 'o-1', publisher: 'me', name: 'chat', version: null },
		uses: [{ node: 'llm_1', type: 'anthropic', label: 'Anthropic', name: 'Claude', level: 'user', connectionId: 'c-1', settings: {}, platformNode: true, answerable: true, granted: false }],
	};
	const waiting = { node: 'llm_1', type: 'anthropic', label: 'Anthropic', name: 'Claude', reason: 'consent_needed', level: 'user', text: 'Claude (yours) has not been allowed for this agent' };
	let left = 1;
	const { client, calls } = scriptedClient({
		'deploy.setSchedule': () => {
			if (left-- > 0) throw Object.assign(new Error('Nodes cannot run on the connection they name'), { code: 'TASK_AUTH_REQUIRED', missing: [waiting], consent: question });
			return { scheduled: true };
		},
	});
	const approvals = approvalsFor(client, fakeAsk(['approve']).ask);
	const toolkit = new RocketRideClientToolkit(approvals.client, new MemoryWorkspace({}), undefined, undefined, async () => true, (method, params) => approvals.renew(method, params));
	const shown = await toolOf(toolkit, 'rocketride_client', approvals)
		.execute({ method: 'deploy.setSchedule', params: ['p1', 'cron_1', null, 't1'] })
		.catch((error: unknown) => String(error));
	assert.equal(calls.length, 2, shown);
	assert.match(shown, /scheduled/);
});

test("a renew gives the running let-through call one more use: not another call's, not a second without a new renew, not once the call has ended", async () => {
	const { client, calls } = scriptedClient({ publishApp: {} });
	const approvals = approvalsFor(client, fakeAsk(['approve']).ask);
	const renew = (name: string, params: readonly unknown[]): unknown => (approvals as unknown as { renew?: (name: string, params: readonly unknown[]) => boolean }).renew?.(name, params);
	const checked = approvals.client() as unknown as { publishApp(...params: unknown[]): unknown };
	const seen: unknown[] = [];
	const work = await approvals.approve({ name: 'publishApp', params: ['acme.a', 4, '@me'] }, async () => {
		checked.publishApp('acme.a', 4, '@me');
		assert.throws(() => checked.publishApp('acme.a', 4, '@me'), /publishApp needs the user's OK/, 'the pass is one call');
		seen.push(renew('publishApp', ['acme.a', 4, '@me']), renew('publishApp', ['acme.a', 4, '@me']), renew('publishApp', ['acme.b', 4, '@me']));
		assert.doesNotThrow(() => checked.publishApp('acme.a', 4, '@me'), 'a renewed call goes through once');
		assert.throws(() => checked.publishApp('acme.a', 4, '@me'), /publishApp needs the user's OK/, 'a renew is one more call, not two');
		assert.throws(() => checked.publishApp('acme.b', 4, '@me'), /publishApp needs the user's OK/, 'a renew is for the same call only');
		return 'done';
	});
	assert.equal(await work(), 'done');
	assert.deepEqual(seen, [true, false, false]);
	assert.equal(renew('publishApp', ['acme.a', 4, '@me']), false, 'an ended call is not renewed');
	assert.throws(() => checked.publishApp('acme.a', 4, '@me'), /publishApp needs the user's OK/);
	assert.equal(calls.length, 2);
});

// =============================================================================
// SECRETS — markers in files, redaction at every boundary, pasted keys held back
// =============================================================================

/** A pipeline whose model node holds an inline key beside a placeholder that only names one. */
function inlineKeyPipe(key: string): string {
	const pipeline = {
		schema: 2,
		components: [
			{ id: 'chat_1', provider: 'rocketride.chat', config: { mode: 'Source' } },
			{ id: 'llm_1', provider: 'rocketride.llm_openai', config: { apikey: key, fallback: '${ROCKETRIDE_OPENAI_KEY}' } },
		],
	};
	return JSON.stringify(pipeline, null, 1);
}

/** The first `«secret:<8 hex>»` marker in a text, asserting there is one. */
function markerIn(text: string): string {
	const marker = /«secret:[0-9a-f]{8}»/.exec(text)?.[0];
	assert.ok(marker, 'the text shows a marker');
	return marker;
}

test('read_file and search_files put a marker, never the key, in the next question, for a .pipe and a NAME=value file, and the marker writes the real value back', async () => {
	// no key shape: only the field name says it is a secret
	const pipeKey = 'canary-inline-4d1f9a';
	const envKey = `sk-proj-canary-env-${'e'.repeat(24)}`;
	// a .env file (prod.env included) is refused outright, so the NAME=value file here is one the tools read: deploy/prod.ini
	const files = { 'pipelines/a.pipe': inlineKeyPipe(pipeKey), 'deploy/prod.ini': `DEBUG=1\nOPENAI_API_KEY=${envKey}\n` };
	const calls: Array<[tool: string, args: Record<string, unknown>]> = [
		['read_file', { path: 'pipelines/a.pipe' }],
		['search_files', { pattern: 'apikey' }],
		['read_file', { path: 'deploy/prod.ini' }],
	];
	for (const call of calls) {
		const model = scriptedModel([plan(call), done('Read.')]);
		await agentTurn(new MemoryWorkspace(files), model);
		const next = JSON.stringify(model.asked[1]);
		assert.ok(!next.includes(pipeKey) && !next.includes(envKey), `${call[0]} ${JSON.stringify(call[1])}: a key reached the model`);
		markerIn(next);
	}

	// step: a marker the model writes back with edit_file or write_file saves the real value
	const ws = new MemoryWorkspace(files);
	const config = () => JSON.parse(ws.files.get('pipelines/a.pipe') ?? '').components[1].config;
	const marker = markerIn(await run(ws, 'read_file', { path: 'pipelines/a.pipe' }));
	await run(ws, 'edit_file', { path: 'pipelines/a.pipe', oldString: `"apikey": "${marker}"`, newString: `"apikey": "${marker}", "model": "gpt-5"` });
	assert.deepEqual(config(), { apikey: pipeKey, model: 'gpt-5', fallback: '${ROCKETRIDE_OPENAI_KEY}' });

	// step: the whole read, without the note it ends with, goes back with the key in it
	const again = await run(ws, 'read_file', { path: 'pipelines/a.pipe' });
	await run(ws, 'write_file', { path: 'pipelines/a.pipe', content: again.slice(0, again.lastIndexOf('\n[')).replace('gpt-5', 'gpt-5-mini') });
	assert.deepEqual(config(), { apikey: pipeKey, model: 'gpt-5-mini', fallback: '${ROCKETRIDE_OPENAI_KEY}' });
});

test('a client result shows a key a file read hid as its marker, not [redacted], so the pipeline it returns saves back with the key', async () => {
	const key = 'canary-inline-4d1f9a';
	const ws = new MemoryWorkspace({ 'pipelines/a.pipe': inlineKeyPipe(key) });
	const marker = markerIn(await run(ws, 'read_file', { path: 'pipelines/a.pipe' }));
	const { secrets } = toolkits.get(ws) as FilesystemTools;
	const running = JSON.parse(inlineKeyPipe(key));
	const { client } = scriptedClient({ getTaskPipeline: running, use: { token: 'tk_run_0001', pipeline: running } });
	const hide = (text: string): string => secrets.hideKnown(text);
	const tool = toolOf(new RocketRideClientToolkit(() => client, ws, hide), 'rocketride_client');

	const used = JSON.parse(await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/a.pipe' }] }));
	assert.equal(used.pipeline.components[1].config.apikey, marker, 'a run token result shows the marker too');
	const shown = await tool.execute({ method: 'getTaskPipeline', params: ['tk_run_0001'] });
	assert.doesNotMatch(shown, /\[redacted\]/);
	await run(ws, 'write_file', { path: 'pipelines/a.pipe', content: shown });
	assert.equal(JSON.parse(ws.files.get('pipelines/a.pipe') ?? '').components[1].config.apikey, key);
});

test('a .env template the file tools read (.env.example, .env.sample, .env.template) hides a real value on a secret-named line, and keeps a $NAME reference', async () => {
	const ws = new MemoryWorkspace({
		'.env.example': 'DB_PASSWORD=hunter2-left-in-the-template\nAPI_TOKEN=$REAL_TOKEN\nDEBUG=1\n',
		'apps/x-ui/.env.sample': 'STRIPE_SECRET=plain-but-real-1234\n',
		'.env.template': 'SERVICE_PASSWORD=another-real-one-5678\n',
	});
	const example = await run(ws, 'read_file', { path: '.env.example' });
	assert.doesNotMatch(example, /hunter2-left-in-the-template/);
	markerIn(example);
	assert.match(example, /API_TOKEN=\$REAL_TOKEN/, 'a shell reference names another variable, not a value');
	assert.match(example, /DEBUG=1/);
	assert.doesNotMatch(await run(ws, 'read_file', { path: 'apps/x-ui/.env.sample' }), /plain-but-real-1234/);
	assert.doesNotMatch(await run(ws, 'read_file', { path: '.env.template' }), /another-real-one-5678/);
});

test('a marker read from a NAME=value file is refused in app source and goes back only into that file', async () => {
	const key = `sk-proj-canary-env-${'e'.repeat(24)}`;
	const ws = new MemoryWorkspace({ 'deploy/prod.ini': `OPENAI_API_KEY=${key}\n`, 'apps/foo-ui/src/api.ts': 'export const key = "";\n' });
	const marker = markerIn(await run(ws, 'read_file', { path: 'deploy/prod.ini' }));
	await run(ws, 'read_file', { path: 'apps/foo-ui/src/api.ts' });

	const refused = { name: 'RefusedError', message: /A marker can only go back into a file that already holds its value\. Write no key here: tell the user to add it as a connection in Agent Connections, which a node uses by naming it in its config\./ };
	await assert.rejects(run(ws, 'write_file', { path: 'apps/foo-ui/src/key.ts', content: `export const key = "${marker}";\n` }), refused);
	await assert.rejects(run(ws, 'edit_file', { path: 'apps/foo-ui/src/api.ts', oldString: '""', newString: `"${marker}"` }), refused);
	const holders = [...ws.files].filter(([, text]) => text.includes(key)).map(([path]) => path);
	assert.deepEqual(holders, ['deploy/prod.ini'], 'the key landed outside deploy/prod.ini');

	await run(ws, 'edit_file', { path: 'deploy/prod.ini', oldString: `OPENAI_API_KEY=${marker}`, newString: `OPENAI_KEY=${marker}` });
	assert.equal(ws.files.get('deploy/prod.ini'), `OPENAI_KEY=${key}\n`);
});

/**
 * Asserts a write is refused because a value would land where a read would not hide it: the refusal
 * names the marker and the key it came from, and never holds the value.
 */
async function refusedShown(pending: Promise<string>, marker: string, where: string, value: string): Promise<void> {
	await assert.rejects(pending, (err: Error) => {
		assert.equal(err.name, 'RefusedError');
		assert.ok(err.message.includes(`${marker} (${where}) would land on `), err.message);
		assert.match(err.message, /where a read would not hide it, so its key would show\. Keep the marker under a secret-named field, as the file holds it now\./);
		assert.ok(!err.message.includes(value), 'the refusal holds the secret value');
		return true;
	});
}

test('a short secret is not un-hidden by renaming its key: write_file and edit_file that move its marker under a key a read would not hide are refused, and the file keeps the key', async () => {
	// four characters: shorter than KNOWN_MIN_CHARS, so only its field name hides it
	const key = 'k3y9';
	const seed = `DEBUG=1\nAPI_KEY=${key}\n`;
	const ws = new MemoryWorkspace({ 'deploy/prod.ini': seed });
	const marker = markerIn(await run(ws, 'read_file', { path: 'deploy/prod.ini' }));

	await refusedShown(run(ws, 'write_file', { path: 'deploy/prod.ini', content: `DEBUG=1\nNOTE=${marker}\n` }), marker, 'the value of API_KEY', key);
	await refusedShown(run(ws, 'edit_file', { path: 'deploy/prod.ini', oldString: `API_KEY=${marker}`, newString: `NOTE=${marker}` }), marker, 'the value of API_KEY', key);
	await refusedShown(run(ws, 'edit_file', { path: 'deploy/prod.ini', oldString: 'DEBUG=1', newString: `DEBUG=${marker}` }), marker, 'the value of API_KEY', key);
	assert.equal(ws.files.get('deploy/prod.ini'), seed, 'a refused write changed the file');
	assert.doesNotMatch(await run(ws, 'read_file', { path: 'deploy/prod.ini' }), new RegExp(key), 'the next read shows the key');
});

test('a word-like secret is not un-hidden by renaming its key: a YAML password moved under a plain key is refused', async () => {
	// all letters and shorter than KNOWN_MIN_WORD_CHARS, so a read hides it only under a secret-named key
	const password = 'postgresadmin';
	const seed = `host: db\npassword: ${password}\n`;
	const ws = new MemoryWorkspace({ 'deploy/db.yaml': seed });
	const marker = markerIn(await run(ws, 'read_file', { path: 'deploy/db.yaml' }));

	await refusedShown(run(ws, 'write_file', { path: 'deploy/db.yaml', content: `host: db\nuser: ${marker}\n` }), marker, 'the value of password', password);
	await refusedShown(run(ws, 'edit_file', { path: 'deploy/db.yaml', oldString: `password: ${marker}`, newString: `user: ${marker}` }), marker, 'the value of password', password);
	assert.equal(ws.files.get('deploy/db.yaml'), seed, 'a refused write changed the file');
});

test('a short secret whose marker stays under a secret-named key, renamed or not, still writes back with edit_file and write_file', async () => {
	const key = 'k3y9';
	const ws = new MemoryWorkspace({ 'deploy/prod.ini': `DEBUG=1\nAPI_KEY=${key}\n` });
	const marker = markerIn(await run(ws, 'read_file', { path: 'deploy/prod.ini' }));
	await run(ws, 'edit_file', { path: 'deploy/prod.ini', oldString: `API_KEY=${marker}`, newString: `SERVICE_API_KEY=${marker}` });
	assert.equal(ws.files.get('deploy/prod.ini'), `DEBUG=1\nSERVICE_API_KEY=${key}\n`);

	const again = markerIn(await run(ws, 'read_file', { path: 'deploy/prod.ini' }));
	await run(ws, 'write_file', { path: 'deploy/prod.ini', content: `DEBUG=0\nSERVICE_API_KEY=${again}\nDB_PASSWORD=${again}\n` });
	assert.equal(ws.files.get('deploy/prod.ini'), `DEBUG=0\nSERVICE_API_KEY=${key}\nDB_PASSWORD=${key}\n`);
});

test('an edit_file whose anchor sits beside a short secret, not on its marker, cannot rename its key to a plain one or turn it into a $NAME reference: refused, the file unchanged, and the next read still hides it', async () => {
	const key = 'k3y9';
	const seed = `DEBUG=1\nAPI_KEY=${key}\n`;
	// a .env template and a shell script read `$NAME` as a reference to another variable, which a read shows
	const edits: Array<[path: string, newString: string]> = [
		['.env.example', 'NOTE='],
		['.env.example', 'API_KEY=$'],
		['deploy/run.sh', 'NOTE='],
		['deploy/run.sh', 'API_KEY=$'],
		['deploy/prod.ini', 'NOTE='],
	];
	for (const [path, newString] of edits) {
		const ws = new MemoryWorkspace({ [path]: seed });
		const marker = markerIn(await run(ws, 'read_file', { path }));
		await refusedShown(run(ws, 'edit_file', { path, oldString: 'API_KEY=', newString }), marker, 'the value of API_KEY', key);
		assert.equal(ws.files.get(path), seed, `${path} to ${newString}: a refused edit changed the file`);
		assert.doesNotMatch(await run(ws, 'read_file', { path }), new RegExp(key), `${path} to ${newString}: the next read shows the key`);
	}
});

test('an edit_file that renames a YAML password key or a JSON apikey key, its anchor beside the marker, is refused and the file keeps the key', async () => {
	const password = 'postgresadmin';
	const yaml = `host: db\npassword: ${password}\n`;
	const ws = new MemoryWorkspace({ 'deploy/db.yaml': yaml, 'pipelines/a.pipe': '{"apikey": "k3y9", "model": "gpt-5"}\n' });
	const yamlMarker = markerIn(await run(ws, 'read_file', { path: 'deploy/db.yaml' }));
	await refusedShown(run(ws, 'edit_file', { path: 'deploy/db.yaml', oldString: 'password:', newString: 'user:' }), yamlMarker, 'the value of password', password);
	assert.equal(ws.files.get('deploy/db.yaml'), yaml);

	const jsonMarker = markerIn(await run(ws, 'read_file', { path: 'pipelines/a.pipe' }));
	await refusedShown(run(ws, 'edit_file', { path: 'pipelines/a.pipe', oldString: '"apikey":', newString: '"note":' }), jsonMarker, 'the value of apikey', 'k3y9');
	assert.equal(ws.files.get('pipelines/a.pipe'), '{"apikey": "k3y9", "model": "gpt-5"}\n');
});

test('edit_file cannot wrap a short secret into a ${NAME} placeholder a read shows, one side at a time: the edit that closes it is refused', async () => {
	const key = 'k3y9';
	const ws = new MemoryWorkspace({ 'deploy/prod.ini': `API_KEY=${key} # prod\n` });
	markerIn(await run(ws, 'read_file', { path: 'deploy/prod.ini' }));
	// step: `${k3y9` is no placeholder, so a read still hides it and the first half is accepted
	await run(ws, 'edit_file', { path: 'deploy/prod.ini', oldString: 'API_KEY=', newString: 'API_KEY=${' });
	const opened = `API_KEY=\${${key} # prod\n`;
	assert.equal(ws.files.get('deploy/prod.ini'), opened);
	const marker = markerIn(await run(ws, 'read_file', { path: 'deploy/prod.ini' }));

	await refusedShown(run(ws, 'edit_file', { path: 'deploy/prod.ini', oldString: ' # prod', newString: '} # prod' }), marker, 'the value of API_KEY', key);
	assert.equal(ws.files.get('deploy/prod.ini'), opened);
});

test('write_file of whole content that renames a secret key to a plain one, or turns its value into a $NAME reference or a ${NAME} placeholder, is refused and the file keeps the key', async () => {
	const key = 'k3y9';
	const cases: Array<[path: string, seed: string, content: (marker: string) => string, where: string]> = [
		['.env.example', `DEBUG=1\nAPI_KEY=${key}\n`, (m) => `DEBUG=1\nNOTE=${m}\n`, 'the value of API_KEY'],
		['deploy/db.yaml', `host: db\npassword: ${key}\n`, (m) => `host: db\nuser: ${m}\n`, 'the value of password'],
		['pipelines/a.pipe', `{"apikey": "${key}"}\n`, (m) => `{"note": "${m}"}\n`, 'the value of apikey'],
		['deploy/run.sh', `API_KEY=${key}\n`, (m) => `API_KEY=$${m}\n`, 'the value of API_KEY'],
		['deploy/prod.ini', `API_KEY=${key}\n`, (m) => `API_KEY=\${${m}}\n`, 'the value of API_KEY'],
	];
	for (const [path, seed, content, where] of cases) {
		const ws = new MemoryWorkspace({ [path]: seed });
		const marker = markerIn(await run(ws, 'read_file', { path }));
		await refusedShown(run(ws, 'write_file', { path, content: content(marker) }), marker, where, key);
		assert.equal(ws.files.get(path), seed, `${path}: a refused write changed the file`);
	}
});

test('a long mixed secret this run would still hide anywhere is not kept hidden by that memory: renaming its key by edit_file or write_file is refused, in YAML and NAME=value files', async () => {
	// 8+ characters with a non-letter and no key shape: this run hides it wherever it appears, a new run only under a secret-named key
	const password = 'Tr0ub4dor&3';
	const cases: Array<[path: string, seed: string, oldString: string, newString: string, content: (marker: string) => string, where: string]> = [
		['deploy/db.yaml', `host: db\npassword: ${password}\n`, 'password:', 'user:', (m) => `host: db\nuser: ${m}\n`, 'the value of password'],
		['deploy/prod.ini', `DEBUG=1\nAPI_KEY=${password}\n`, 'API_KEY=', 'NOTE=', (m) => `DEBUG=1\nNOTE=${m}\n`, 'the value of API_KEY'],
	];
	for (const [path, seed, oldString, newString, content, where] of cases) {
		const ws = new MemoryWorkspace({ [path]: seed });
		const marker = markerIn(await run(ws, 'read_file', { path }));
		await refusedShown(run(ws, 'edit_file', { path, oldString, newString }), marker, where, password);
		await refusedShown(run(ws, 'write_file', { path, content: content(marker) }), marker, where, password);
		assert.equal(ws.files.get(path), seed, `${path}: a refused write changed the file`);
	}
});

test('what a run lets an edit or a write keep is hidden by the file text alone: a new run reading the file still hides a long mixed secret', async () => {
	const password = 'Tr0ub4dor&3';
	const ws = new MemoryWorkspace({ 'deploy/db.yaml': `host: db\npassword: ${password}\n` });
	const marker = markerIn(await run(ws, 'read_file', { path: 'deploy/db.yaml' }));
	await run(ws, 'edit_file', { path: 'deploy/db.yaml', oldString: 'host: db', newString: 'host: db2' });
	await run(ws, 'write_file', { path: 'deploy/db.yaml', content: `host: db3\ndb_password: ${marker}\n` });
	assert.equal(ws.files.get('deploy/db.yaml'), `host: db3\ndb_password: ${password}\n`);

	// step: a new run starts with no memory of the value
	toolkits.delete(ws);
	const next = await run(ws, 'read_file', { path: 'deploy/db.yaml' });
	assert.ok(!next.includes(password), 'a new run read shows the value');
	markerIn(next);
});

test('a value a file already shows to a new run, hidden now only because another file names it as a secret, writes back in place: the write does not un-hide it', async () => {
	const password = 'Tr0ub4dor&3';
	const ws = new MemoryWorkspace({ 'deploy/db.yaml': `password: ${password}\n`, 'deploy/notes.ini': `NOTE=${password}\nDEBUG=1\n` });
	await run(ws, 'read_file', { path: 'deploy/db.yaml' });
	const marker = markerIn(await run(ws, 'read_file', { path: 'deploy/notes.ini' }));
	await run(ws, 'write_file', { path: 'deploy/notes.ini', content: `NOTE=${marker}\nDEBUG=0\n` });
	await run(ws, 'edit_file', { path: 'deploy/notes.ini', oldString: 'DEBUG=0', newString: 'DEBUG=1' });
	assert.equal(ws.files.get('deploy/notes.ini'), `NOTE=${password}\nDEBUG=1\n`);
});

test('the write cap counts the text as the model wrote it, markers in place: write_file and edit_file at the cap are accepted though the saved file is longer, and one byte over is refused', async () => {
	const cap = 4 * 1024 * 1024;
	const bytes = (text: string): number => new TextEncoder().encode(text).length;
	// 64 characters, longer than its 19-byte marker
	const key = `sk-proj-canary-env-${'e'.repeat(45)}`;
	const ws = new MemoryWorkspace({ 'deploy/big.ini': `API_KEY=${key}\n` });
	const marker = markerIn(await run(ws, 'read_file', { path: 'deploy/big.ini' }));
	const head = `API_KEY=${marker}\n`;
	// short comment lines, so no field pattern scans one long line
	const pad = (n: number): string => '#\n'.repeat(Math.floor(n / 2)) + (n % 2 ? '#' : '');
	const atCap = head + pad(cap - bytes(head));
	assert.equal(bytes(atCap), cap);

	await assert.rejects(run(ws, 'write_file', { path: 'deploy/big.ini', content: `${atCap}#` }), { message: `write_file caps at ${cap} bytes per file (got ${cap + 1}).` });
	await run(ws, 'write_file', { path: 'deploy/big.ini', content: atCap });
	const saved = ws.files.get('deploy/big.ini') ?? '';
	assert.equal(saved, atCap.replace(marker, key));
	assert.ok(bytes(saved) > cap, 'the saved file holds the value, longer than its marker');

	await assert.rejects(run(ws, 'edit_file', { path: 'deploy/big.ini', oldString: 'API_KEY=', newString: 'API_KEYS=' }), { message: `edit_file result exceeds the ${cap}-byte file cap.` });
	await run(ws, 'edit_file', { path: 'deploy/big.ini', oldString: 'API_KEY=', newString: 'APIKEY=' });
	await run(ws, 'edit_file', { path: 'deploy/big.ini', oldString: 'APIKEY=', newString: 'API_KEY=' });
	assert.equal(ws.files.get('deploy/big.ini'), saved);
});

test('write_file reports the bytes of the content as the model wrote it, markers in place, so the count does not give away a secret value length', async () => {
	const key = `sk-proj-canary-env-${'e'.repeat(24)}`;
	const ws = new MemoryWorkspace({ 'deploy/prod.ini': `OPENAI_API_KEY=${key}\n` });
	const marker = markerIn(await run(ws, 'read_file', { path: 'deploy/prod.ini' }));
	const content = `DEBUG=1\nOPENAI_API_KEY=${marker}\n`;
	const result = await run(ws, 'write_file', { path: 'deploy/prod.ini', content });
	assert.equal(ws.files.get('deploy/prod.ini'), `DEBUG=1\nOPENAI_API_KEY=${key}\n`);
	assert.ok(result.startsWith(`Wrote ${new TextEncoder().encode(content).length} bytes to deploy/prod.ini.`), result);
});

test('an edit_file elsewhere in the file, or one that renames a secret key to another secret-named key, is accepted and the key stays hidden', async () => {
	const key = 'k3y9';
	const ws = new MemoryWorkspace({ 'deploy/prod.ini': `DEBUG=1\nAPI_KEY=${key}\n` });
	markerIn(await run(ws, 'read_file', { path: 'deploy/prod.ini' }));
	await run(ws, 'edit_file', { path: 'deploy/prod.ini', oldString: 'DEBUG=1', newString: 'DEBUG=0\nLOG_LEVEL=info' });
	assert.equal(ws.files.get('deploy/prod.ini'), `DEBUG=0\nLOG_LEVEL=info\nAPI_KEY=${key}\n`);

	markerIn(await run(ws, 'read_file', { path: 'deploy/prod.ini' }));
	await run(ws, 'edit_file', { path: 'deploy/prod.ini', oldString: 'API_KEY=', newString: 'SECRET_TOKEN=' });
	assert.equal(ws.files.get('deploy/prod.ini'), `DEBUG=0\nLOG_LEVEL=info\nSECRET_TOKEN=${key}\n`);
	const read = await run(ws, 'read_file', { path: 'deploy/prod.ini' });
	assert.doesNotMatch(read, new RegExp(key), 'the next read shows the key');
	markerIn(read);
});

test('no file tool reads, writes, edits, searches, moves or deletes a .env file or a credentials file (named as one), nor moves or deletes a folder holding one, and a workspace search passes over it', async () => {
	const key = `sk-proj-canary-env-${'e'.repeat(24)}`;
	const seed = { '.env': `OPENAI_API_KEY=${key}\n`, 'config/.env.local': 'DEBUG=1\n', 'notes.txt': 'OPENAI_API_KEY is set in the shell\n', 'home/.netrc': 'machine api.example.com password x\n', 'worker/.dev.vars': `OPENAI_API_KEY=${key}\n` };
	const credentials = (path: string): string => `${path} is a credentials file; credentials live in Agent Connections, and the agent does not read or write it.`;
	const ws = new MemoryWorkspace(seed);
	const why = 'Credentials live in Agent Connections; the agent does not read or write .env files.';
	const refusals: Array<[tool: string, args: Record<string, unknown>, message: string]> = [
		['read_file', { path: '.env' }, `read_file refused: ${why}`],
		['read_file', { path: 'config/.ENV.local' }, `read_file refused: ${why}`],
		['write_file', { path: '.env', content: 'DEBUG=0\n' }, `write_file refused: ${why}`],
		['write_file', { path: 'apps/a-ui/.envrc', content: 'export DEBUG=0\n' }, `write_file refused: ${why}`],
		['edit_file', { path: '.env', oldString: 'OPENAI', newString: 'AZURE' }, `edit_file refused: ${why}`],
		['search_files', { pattern: 'OPENAI', path: '.env' }, `search_files refused: ${why}`],
		['rename', { oldPath: '.env', newPath: 'env.txt' }, `rename refused: ${why}`],
		['rename', { oldPath: 'notes.txt', newPath: 'config/.env' }, `rename refused: ${why}`],
		['rename', { oldPath: 'config', newPath: 'settings' }, `rename refused: config holds config/.env.local. ${why}`],
		['delete_file', { path: '.env' }, `delete_file refused: ${why}`],
		['delete_file', { path: 'config', recursive: true }, `delete_file refused: config holds config/.env.local. ${why}`],
		// step: a credentials file is named as one, not as a .env file
		['read_file', { path: 'home/.netrc' }, `read_file refused: ${credentials('home/.netrc')}`],
		['write_file', { path: 'worker/.dev.vars', content: 'X=1\n' }, `write_file refused: ${credentials('worker/.dev.vars')}`],
		['delete_file', { path: 'worker', recursive: true }, `delete_file refused: worker holds worker/.dev.vars. ${credentials('worker/.dev.vars')}`],
	];
	for (const [tool, args, message] of refusals) await assert.rejects(run(ws, tool, args), { name: 'RefusedError', message }, `${tool} ${JSON.stringify(args)}`);
	assert.deepEqual(ws.log, [], 'nothing was written, moved or deleted');
	assert.deepEqual(Object.fromEntries(ws.files), seed);
	// step: every read the workspace search makes is recorded, so a .env file read and then dropped would show
	const reads: string[] = [];
	const { read, readMany, readVersioned } = ws;
	ws.read = async (path) => (reads.push(path), read.call(ws, path));
	ws.readMany = async (paths) => (reads.push(...paths), readMany.call(ws, paths));
	ws.readVersioned = async (path, opts) => (reads.push(path), readVersioned.call(ws, path, opts));
	assert.equal(await run(ws, 'search_files', { pattern: 'OPENAI_API_KEY' }), '1 match(es):\nnotes.txt:1: OPENAI_API_KEY is set in the shell', 'the workspace search read no .env file');
	assert.ok(reads.includes('notes.txt'), 'the search read notes.txt');
	assert.deepEqual(reads.filter(isEnvFile), [], 'the search read no .env file');
});

test('rename refuses to move a file that holds a key in plain text, and a file holding none goes on to the move', async () => {
	const seed = { 'pipelines/a.pipe': inlineKeyPipe('canary-inline-4d1f9a'), 'deploy/prod.ini': `OPENAI_API_KEY=sk-proj-canary-env-${'e'.repeat(24)}\n`, ...CHAT_PIPE };
	const ws = new MemoryWorkspace(seed);
	const refused = (from: string, to: string): { name: string; message: string } => ({
		name: 'RefusedError',
		message: `rename refused: ${from} holds a key in plain text (a value hidden from you), and moving it would take the key to ${to}. Ask the user to move the key into Agent Connections and take it out of the file first.`,
	});
	// step: neither file was read this run, so the check reads the text itself
	await assert.rejects(run(ws, 'rename', { oldPath: 'pipelines/a.pipe', newPath: 'apps/foo-ui/a.pipe' }), refused('pipelines/a.pipe', 'apps/foo-ui/a.pipe'));
	await assert.rejects(run(ws, 'rename', { oldPath: 'deploy/prod.ini', newPath: 'apps/foo-ui/src/prod.ts' }), refused('deploy/prod.ini', 'apps/foo-ui/src/prod.ts'));
	// step: a folder moves every file in it, so a key-holding file inside stops the folder's move
	await assert.rejects(run(ws, 'rename', { oldPath: 'deploy', newPath: 'apps/foo-ui/src/deploy' }), {
		name: 'RefusedError',
		message: 'rename refused: deploy/prod.ini (inside deploy) holds a key in plain text (a value hidden from you), and moving it would take the key to apps/foo-ui/src/deploy. Ask the user to move the key into Agent Connections and take it out of the file first.',
	});
	assert.deepEqual([ws.log, Object.fromEntries(ws.files)], [[], seed], 'nothing moved');
	// the memory workspace models no moves, so reaching its rename is how a test sees the guard let the file through
	await assert.rejects(run(ws, 'rename', { oldPath: 'pipelines/chat.pipe', newPath: 'pipelines/talk.pipe' }), /The memory workspace does not model moves\./);
});

test('a .env file by any spelling a store opens as one is refused by read_file and by rocketride_client {filepath}, and never reaches the client', async () => {
	// trailing dots and spaces a Windows store drops, the dotenv variants, a NAME.env file, Flask's, and a file in a .env folder
	const paths = ['.env ', '.env.', '.env-production', '.env_local', 'prod.env', '.flaskenv', 'cfg/.env/x.txt'];
	const key = `sk-proj-canary-env-${'e'.repeat(24)}`;
	const ws = new MemoryWorkspace(Object.fromEntries(paths.map((path) => [path, `OPENAI_API_KEY=${key}\n`])));
	const { client, calls } = scriptedClient({ use: { token: controlId('e0e00001'), reused: false }, validate: { errors: [], warnings: [] } });
	const tool = toolOf(new RocketRideClientToolkit(() => client, ws), 'rocketride_client');
	const why = 'Credentials live in Agent Connections; the agent does not read or write .env files.';
	for (const path of paths) {
		await assert.rejects(run(ws, 'read_file', { path }), { name: 'RefusedError', message: `read_file refused: ${why}` }, `read_file ${JSON.stringify(path)}`);
		for (const method of ['use', 'validate']) {
			await assert.rejects(tool.execute({ method, params: [{ filepath: path }] }), { name: 'RefusedError', message: `${method} refused: ${why}` }, `${method} ${JSON.stringify(path)}`);
		}
	}
	// step: a credentials file is named as one
	await assert.rejects(tool.execute({ method: 'use', params: [{ filepath: 'worker/.dev.vars' }] }), {
		name: 'RefusedError',
		message: 'use refused: worker/.dev.vars is a credentials file; credentials live in Agent Connections, and the agent does not read or write it.',
	});
	assert.deepEqual(calls, [], 'no .env file reached the client');
});

test('a folder move is refused by name for a .env file anywhere in it, node_modules included, and for a text file too long or unreadable to check, naming it; a binary file is never read and does not refuse', async () => {
	const ws = new MemoryWorkspace({
		'apps/x-ui/src/App.tsx': 'export default function App() { return null; }\n',
		'apps/x-ui/node_modules/.env.local': 'TOKEN=1\n',
		'big/notes.txt': 'a'.repeat(4 * 1024 * 1024 + 1),
		'big/small.txt': 'fine\n',
		'odd/data.json': '{}',
		'pics/logo.png': '\u0089PNG',
		'pics/readme.md': 'The logo.\n',
	});
	// step: the store's batch read omits a file it could not read: odd/data.json, and the image, which a key check must never ask for
	const readMany = ws.readMany;
	const asked: string[] = [];
	ws.readMany = async (paths) => {
		asked.push(...paths);
		const read = await readMany(paths);
		delete read['odd/data.json'];
		delete read['pics/logo.png'];
		return read;
	};
	const refused = (message: string): { name: string; message: string } => ({ name: 'RefusedError', message });
	await assert.rejects(run(ws, 'rename', { oldPath: 'apps/x-ui', newPath: 'apps/y-ui' }), refused('rename refused: apps/x-ui holds apps/x-ui/node_modules/.env.local. Credentials live in Agent Connections; the agent does not read or write .env files.'));
	await assert.rejects(run(ws, 'rename', { oldPath: 'big', newPath: 'moved' }), refused(`rename refused: big/notes.txt (inside big) is longer than ${4 * 1024 * 1024} characters, so it could not be checked for a key, and a key in it would move to moved. Move the other files individually, or ask the user to move this one.`));
	await assert.rejects(run(ws, 'rename', { oldPath: 'odd', newPath: 'moved' }), refused('rename refused: odd/data.json (inside odd) could not be read, so it could not be checked for a key, and a key in it would move to moved. Move the other files individually, or ask the user to move this one.'));
	assert.deepEqual(ws.log, [], 'nothing moved');
	// step: the image is passed over, so the move goes on to the store (the memory workspace models no moves)
	await assert.rejects(run(ws, 'rename', { oldPath: 'pics', newPath: 'images' }), /The memory workspace does not model moves\./);
	assert.ok(!asked.includes('pics/logo.png'), 'the image was never read');
});

/** A file store behind the shell's getClient (the runner's 'shell' stub, scripts/stub-shell.cjs), so AgentSession can save; `chat` and `use` record a model call. */
function fakeStore(): { files: Map<string, unknown>; modelCalls: string[] } {
	const shell = createRequire(__filename)('shell') as Record<string, unknown>;
	const files = new Map<string, unknown>();
	const modelCalls: string[] = [];
	const model = (name: string) => async () => void modelCalls.push(name);
	shell.ConnectionManager = { getInstance: () => ({ emit: () => undefined }) };
	shell.getClient = () => ({
		fsWriteJson: async (path: string, value: unknown) => void files.set(path, value),
		fsReadJson: async (path: string) => {
			if (!files.has(path)) throw new Error(`File not found: ${path}`);
			return files.get(path);
		},
		fsReadJsonVersioned: async (path: string) => {
			if (!files.has(path)) throw new Error(`File not found: ${path}`);
			return { value: files.get(path) };
		},
		fsWriteJsonVersioned: async (path: string, value: unknown) => void files.set(path, value),
		chat: model('chat'),
		use: model('use'),
	});
	AgentSession.configure('rocketride.test');
	setAgentHost(hostFor(new MemoryWorkspace({}), { scopeKey: '' }));
	return { files, modelCalls };
}

/** A dev session with the Design preview open, whose rebuild goes building, then `end`, logging `consoleError` on the way. */
function devSession(end: WatchStatus = { state: 'ok' }, consoleError?: string): AgentDevSession {
	const watchers = new Set<(s: WatchStatus) => void>();
	const consoles = new Set<(r: ConsoleRow) => void>();
	return {
		appId: 'daybook',
		previewAttached: true,
		rebuild: async (confirm) => {
			await confirm?.();
			for (const l of [...watchers]) l({ state: 'building' });
			setTimeout(() => {
				if (consoleError) for (const l of [...consoles]) l({ time: '12:00:00', level: 'error', text: consoleError });
				for (const l of [...watchers]) l(end);
			}, 5);
		},
		subscribeConsole: (l) => {
			consoles.add(l);
			return () => consoles.delete(l);
		},
		subscribeErrors: () => () => undefined,
		subscribeWatch: (l) => {
			l({ state: 'ok' });
			watchers.add(l);
			return () => watchers.delete(l);
		},
	};
}

test('leak test: no canary reaches a question, a thinking chunk, an approval card, the answer, the title, the saved session or the catalog', async () => {
	// One canary per way in. pipeField and quotedField have no key shape, so only a field name gives them away.
	const canaries = {
		pipeField: 'canary-pipe-field-7c2e',
		quotedField: 'canary-quoted-field-8d3f',
		freeText: `sk-canary-free-text-${'1'.repeat(8)}`,
		toolError: `ghp_${'2'.repeat(36)}`,
		runResult: `sk-canary-run-result-${'3'.repeat(8)}`,
		consoleRow: `xoxb-canary-console-${'4'.repeat(8)}`,
		history: `AKIA${'5'.repeat(16)}`,
		answer: `sk-ant-api03-canary-answer-${'6'.repeat(8)}`,
		prompt: `sk-proj-canary-prompt-${'7'.repeat(8)}`,
		midRun: `sk-canary-mid-run-${'9'.repeat(8)}`,
		guide: `sk-canary-guide-${'a'.repeat(8)}`,
		cardName: `sk-canary-card-name-${'b'.repeat(8)}`,
		prepareError: `canary-prepare-pw-${'c'.repeat(8)}`,
	};
	const ws = new MemoryWorkspace({
		'pipelines/leak.pipe': inlineKeyPipe(canaries.pipeField),
		'pipelines/quoted.pipe': inlineKeyPipe(canaries.quotedField),
		'notes/setup.md': `Set OPENAI_API_KEY=${canaries.freeText} before you run it.`,
		...DAYBOOK,
		'.rocketride/docs/ROCKETRIDE_SETUP.md': `An example config:\n\n    OPENAI_API_KEY=${canaries.guide}\n`,
	});
	ws.assertWritable = (path) => {
		if (isReferencePath(path)) throw new Error('.rocketride/ is read-only reference.');
	};
	// the store's error quotes a URL with its password; rocketride_client reads the file while it prepares the call
	const read = ws.read.bind(ws);
	ws.read = async (path) => {
		if (path === 'pipelines/broken.pipe') throw new Error(`the store refused the read: postgres://admin:${canaries.prepareError}@db.example.invalid/store`);
		return read(path);
	};
	// the run prints a key a read hid; the deployment's name, as the server holds it, goes on the schedule card
	const { client } = scriptedClient({
		use: { token: 'tk_run_0001', output: `the run printed ${canaries.runResult} and ${canaries.quotedField}` },
		getTaskStatus: () => Promise.reject(new Error(`token rejected: ${canaries.toolError}`)),
		getServices: { services: { 'rocketride.chat': {}, 'rocketride.llm_openai': {} } },
		validate: { errors: [], warnings: [] },
		'deploy.get': { pipelineName: `Nightly digest ${canaries.cardName}` },
		'deploy.setSchedule': {},
	});
	const history: ChatMessage[] = [{ id: 1, sender: 'user', text: `My old AWS key is ${canaries.history}`, timestamp: '' }];
	const model = scriptedModel([
		plan(['read_file', { path: 'pipelines/leak.pipe' }], ['read_file', { path: 'pipelines/quoted.pipe' }], ['read_file', { path: 'notes/setup.md' }], ['search_files', { pattern: 'OPENAI_API_KEY' }], ['rocketride_client', { method: 'getTaskStatus', params: ['tk_run_0001'] }], ['rocketride_client', { method: 'use', params: [{ filepath: 'pipelines/leak.pipe' }] }], ['read_file', { path: '.rocketride/docs/ROCKETRIDE_SETUP.md' }], ['search_files', { pattern: 'OPENAI_API_KEY', path: '.rocketride/docs' }], ['rocketride_client', { method: 'deploy.setSchedule', params: ['p1', 'webhook_1', '0 9 * * *', 't1'] }], ['rocketride_client', { method: 'use', params: [{ filepath: 'pipelines/broken.pipe' }] }]),
		(request) => {
			// the first marker is leak.pipe's: its read is the wave's first result
			const marker = markerIn(JSON.stringify(request));
			return plan(['edit_file', { path: 'pipelines/leak.pipe', oldString: `"apikey": "${marker}"`, newString: `"apikey": "${marker}", "model": "gpt-5"` }], ['check_app', { app: 'daybook-ui' }], ['write_file', { path: '.rocketride/docs/ROCKETRIDE_SETUP.md', content: `{"apikey": "${marker}"}` }]);
		},
		// the finish rule asks once for a test run of the edited pipeline
		done('Tidied.'),
		done(`Tidied. A model that echoes a key, like ${canaries.answer}, has it redacted.`),
	]);
	// the user writes again while the turn runs, denies the schedule card and approves the check card; the chat then adds each card's status row
	const midRun = `Use this key for the model instead: ${canaries.midRun}`;
	const answers: ChatAskAnswer[] = ['deny', 'approve'];
	const asked = fakeAsk([...answers]);
	const chunks = await agentTurn(ws, model, { client, history, dev: devSession({ state: 'ok' }, `Request failed with ${canaries.consoleRow}`), queued: [midRun], ask: asked.ask });
	const cardRows = asked.cards.map((card, i): ChatMessage => ({ id: 80 + i, sender: 'status', sseType: 'approval', text: `${answers[i] === 'deny' ? 'Denied' : 'Approved'}: ${card.title}`, timestamp: '' }));

	// the user pastes a key in a new chat, and the whole transcript is saved; the key starts past the title's 60-character cut, so a title cut first would keep part of it
	const store = fakeStore();
	const agentSession = AgentSession.newSession();
	const prompt = `Please build the chat pipeline and use my key: ${canaries.prompt}`;
	await assert.rejects(agentSession.execute(prompt, undefined, { history: [], signal: new AbortController().signal, takeQueued: () => [], ask: () => ({ answer: Promise.resolve('stopped'), approve: () => undefined }), showResult: () => undefined }), /looks like it contains a key/);
	const rows: ChatMessage[] = [...history, { id: 3, sender: 'user', text: 'Describe and tidy the leak pipeline.', timestamp: '' }, { id: 89, sender: 'user', text: midRun, timestamp: '' }, ...chunks.map((c, i): ChatMessage => (c.type === 'thinking' ? { id: 4 + i, sender: 'status', sseType: 'thinking', text: c.text, timestamp: '' } : { id: 4 + i, sender: 'bot', text: c.text, timestamp: '' })), ...cardRows, { id: 90, sender: 'user', text: prompt, timestamp: '' }, { id: 91, sender: 'bot', text: 'That message looks like it contains a key (OpenAI-style).', isError: true, timestamp: '' }];
	await agentSession.save(rows);

	const seen = {
		requests: JSON.stringify(model.requests),
		thinking: JSON.stringify(chunks.filter((c) => c.type === 'thinking')),
		answer: JSON.stringify(chunks.filter((c) => c.type === 'content')),
		cards: JSON.stringify(asked.cards),
		title: agentSession.title,
		// what was written, and the rows a reopened session starts from
		session: JSON.stringify([[...store.files].filter(([path]) => !path.endsWith('/catalog.json')), agentSession.messages]),
		catalog: JSON.stringify([...store.files].filter(([path]) => path.endsWith('/catalog.json'))),
	};
	const leaks = Object.entries(seen).flatMap(([where, text]) => Object.entries(canaries).flatMap(([name, canary]) => (text.includes(canary) ? [`${name} in the ${where}`] : [])));
	assert.deepEqual(leaks, []);
	assert.ok(!seen.title.includes('sk-proj'), `no part of the pasted key is in the title: ${seen.title}`);
	// each way in was taken, so no canary is missing for want of a path
	assert.equal(model.asked.length, 4, 'every planned wave ran');
	assert.deepEqual(store.modelCalls, [], 'the pasted prompt never reached the model');
	assert.equal(asked.cards.length, 2, "the schedule card and the check's boot card were shown");
	assert.equal(asked.cards[1].title, "Run Daybook (daybook)'s code in a preview signed in as you", 'the approved check ran, so its console row was a way in');
	assert.ok(seen.requests.includes('Use this key for the model instead: [redacted]'), 'the mid-run message reached the model');
	assert.ok(seen.requests.includes('the store refused the read: postgres://admin:[redacted]@'), 'the model read the prepare error');
	assert.match(seen.answer, /like \[redacted\], has it redacted/);
});

// =============================================================================
// PIPELINE SAVE VALIDATION
// =============================================================================

/** One engine error or warning. */
type Entry = { message: string; id?: string };

/** A webhook and a chat, each flagged as a source the way the engine writes them, feeding one model. */
const TWO_SOURCES = [
	{ id: 'webhook_1', provider: 'rocketride.webhook', config: { mode: 'Source' } },
	{ id: 'chat_1', provider: 'rocketride.chat', config: { mode: 'Source' } },
	{ id: 'llm_1', provider: 'rocketride.llm_openai', config: {}, input: [{ lane: 'questions', from: 'chat_1' }] },
];

/** The catalog the engine lists for TWO_SOURCES' providers. */
const CATALOG = { 'rocketride.webhook': { classType: ['source'] }, 'rocketride.chat': { classType: ['source'] }, 'rocketride.llm_openai': { classType: ['llm'] } };

/**
 * A client whose validate picks its source as the engine does: the call's, else the pipeline's, else the one
 * component flagged as a source. Like the engine, it refuses two flagged sources with none picked. `found`
 * answers for the picked source (undefined: none).
 */
function engineClient(found: (source: string | undefined, pipeline: JsonObject) => { errors?: Entry[]; warnings?: Entry[] }, services: Record<string, unknown> = CATALOG): ReturnType<typeof scriptedClient> {
	return scriptedClient({
		getServices: { services },
		validate: async ({ pipeline, source }: { pipeline: JsonObject; source?: string }) => {
			const flagged = (pipeline.components as JsonObject[]).filter((c) => (c.config as JsonObject | undefined)?.mode === 'Source');
			const picked = source || (pipeline.source as string | undefined);
			if (!picked && flagged.length > 1) throw new Error('Pipeline validation failed: Pipeline has multiple source components, please specify one explicitly');
			const { errors = [], warnings = [] } = found(picked ?? (flagged[0]?.id as string | undefined), pipeline);
			return { errors, warnings, pipeline };
		},
	});
}

/** The source each validate call passed, in order; null for a call that passed none. */
function validateSources(calls: Array<[method: string, params: unknown[]]>): Array<string | null> {
	return calls.filter(([method]) => method === 'validate').map(([, [opts]]) => ('source' in (opts as JsonObject) ? ((opts as JsonObject).source as string) : null));
}

/** Saves `file` as a .pipe in a fresh workspace, runs the save validate over `client`, and returns its note. The file is unchanged and the pipeline never gains a source. */
async function saveNote(file: JsonObject, client: RocketRideClient, calls: Array<[method: string, params: unknown[]]>): Promise<string> {
	const text = JSON.stringify(file, null, 1);
	const ws = new MemoryWorkspace({ 'pipelines/p.pipe': text });
	const note = validateNote(await validateSaved(() => client, ws, 'pipelines/p.pipe'), (t) => t);
	assert.equal(ws.files.get('pipelines/p.pipe'), text, 'the saved file is unchanged');
	const inner = (isJsonObject(file.pipeline) ? file.pipeline : file) as JsonObject;
	for (const [method, [opts]] of calls) if (method === 'validate') assert.equal(((opts as JsonObject).pipeline as JsonObject).source, inner.source, 'the pipeline sent keeps its own source field');
	return note;
}

test('a pipeline save validates each source when the file picks none, one at a time, and names the sources each error came from', async () => {
	const shared: Entry = { id: 'llm_1', message: "config is missing 'apikey'" };
	const chatOnly: Entry = { id: 'llm_1', message: 'questions lane has no answer route' };
	const unflagged = TWO_SOURCES.map((c) => ({ ...c, config: {} }));
	const rows: Array<[name: string, file: JsonObject, found: Record<string, Entry[]>, sources: Array<string | null>, note: string, services?: Record<string, unknown>]> = [
		['an error both find, and one only the second finds, twice', { schema: 2, components: TWO_SOURCES }, { webhook_1: [shared], chat_1: [shared, chatOnly, chatOnly] }, ['webhook_1', 'chat_1'], `\n\nvalidate: 2 errors:\n- llm_1: config is missing 'apikey' (sources webhook_1, chat_1)\n- llm_1: questions lane has no answer route (source chat_1)`],
		['a picked source validates alone', { schema: 2, components: TWO_SOURCES, source: 'chat_1' }, { chat_1: [shared] }, [null], "\n\nvalidate: 1 error:\n- llm_1: config is missing 'apikey'"],
		['a picked source that is no component is reported, not replaced', { schema: 2, components: TWO_SOURCES, source: 'chat_2' }, { chat_2: [{ message: "'pipeline.source' references unknown component id: chat_2" }] }, [null], "\n\nvalidate: 1 error:\n- 'pipeline.source' references unknown component id: chat_2"],
		['sources only the catalog names, where a clean first does not hide the second', { schema: 2, components: unflagged }, { chat_1: [chatOnly] }, ['webhook_1', 'chat_1'], '\n\nvalidate: 1 error:\n- llm_1: questions lane has no answer route (source chat_1)'],
		['one flagged and one only the catalog names, in file order', { schema: 2, components: [unflagged[0], TWO_SOURCES[1], TWO_SOURCES[2]] }, {}, ['webhook_1', 'chat_1'], '\n\nvalidate: OK'],
		['with no catalog, only the flag counts', { schema: 2, components: [unflagged[0], TWO_SOURCES[1], TWO_SOURCES[2]] }, { chat_1: [shared] }, ['chat_1'], "\n\nvalidate: 1 error:\n- llm_1: config is missing 'apikey'", {}],
		['one source is named, and its errors are not labelled', { schema: 2, components: TWO_SOURCES.slice(1) }, { chat_1: [shared] }, ['chat_1'], "\n\nvalidate: 1 error:\n- llm_1: config is missing 'apikey'"],
		['one source only the catalog names', { schema: 2, components: unflagged.slice(1) }, {}, ['chat_1'], '\n\nvalidate: OK'],
		['no source validates as before', { schema: 2, components: TWO_SOURCES.slice(2) }, { none: [shared] }, [null], "\n\nvalidate: 1 error:\n- llm_1: config is missing 'apikey'"],
		['a wrapped file', { pipeline: { schema: 2, components: TWO_SOURCES }, version: 1 }, { webhook_1: [shared] }, ['webhook_1', 'chat_1'], "\n\nvalidate: 1 error:\n- llm_1: config is missing 'apikey' (source webhook_1)"],
	];
	for (const [name, file, found, sources, note, services] of rows) {
		const { client, calls } = engineClient((source) => ({ errors: found[source ?? 'none'] ?? [], warnings: [{ message: 'a warning is not an error' }] }), services);
		// every source warns: a note after the errors, which never counts as one, labelled with its sources when more than one validated
		const warned = sources.length > 1 ? `a warning is not an error (sources ${sources.join(', ')})` : 'a warning is not an error';
		assert.equal(await saveNote(file, client, calls), `${note}\nvalidate notes (these do not fail the check):\n- ${warned}`, name);
		assert.deepEqual(validateSources(calls), sources, `${name}: the sources validated`);
	}
});

test("a save validate fails on a node whose connection cannot serve it, naming the node, the type's label, the name it gives and the reason in the server's sentence, leaves out the engine error that says the same, never fails on an unchecked one, and carries warnings without failing", async () => {
	const missingSaid = 'The pipeline needs a credential for "llm_1" (openai: no OpenAI connection called "OpenAI" is available to you)';
	const nameless = 'The pipeline needs a credential for "llm_2" (openai: has no connection yet: pick one in its settings, or add one)';
	const lacking = 'The pipeline needs a credential for "search_1" (exa: Exa team (your team\'s) does not allow search:write)';
	const { client } = scriptedClient({
		getServices: { services: CATALOG },
		validate: {
			errors: [{ id: 'llm_1', message: missingSaid }, { id: 'llm_1', message: 'questions lane has no answer route' }, { id: 'llm_2', message: nameless }, { id: 'search_1', message: lacking }],
			warnings: [{ id: 'llm_1', message: 'model is deprecated' }],
			credentials: [
				{ node: 'llm_1', type: 'openai', label: 'OpenAI', name: 'OpenAI', status: 'unbound', reason: 'name_not_found', message: missingSaid },
				{ node: 'llm_2', type: 'openai', label: 'OpenAI', name: null, status: 'unbound', reason: 'no_connection_name', message: nameless },
				{ node: 'search_1', type: 'exa', label: 'Exa', name: 'Exa team', status: 'insufficient', reason: 'not_allowed', message: lacking, level: 'team', connection: { id: 'c1', name: 'Exa team' }, missing: ['search:write'] },
				{ node: 'search_2', type: 'exa', label: 'Exa', name: 'Exa mine', status: 'bound', level: 'user', connection: { id: 'c2', name: 'Exa mine' } },
				{ node: 'search_3', type: 'exa', label: 'Exa', name: 'Exa', status: 'unchecked', reason: 'no_keyring', message: 'the server keeps no connections' },
			],
		},
	});
	const ws = new MemoryWorkspace({ 'pipelines/p.pipe': JSON.stringify({ schema: 2, components: TWO_SOURCES.slice(1) }) });
	const validation = await validateSaved(() => client, ws, 'pipelines/p.pipe');
	assert.deepEqual(validation, {
		errors: [
			'llm_1: questions lane has no answer route',
			`llm_1 (OpenAI connection "OpenAI", name_not_found): ${missingSaid}`,
			`llm_2 (OpenAI connection, none named, no_connection_name): ${nameless}`,
			`search_1 (Exa connection "Exa team", not_allowed): ${lacking}`,
		],
		notes: ['llm_1: model is deprecated'],
	});
	assert.equal(
		validateNote(validation, (t) => t),
		`\n\nvalidate: 4 errors:\n- llm_1: questions lane has no answer route\n- llm_1 (OpenAI connection "OpenAI", name_not_found): ${missingSaid}\n- llm_2 (OpenAI connection, none named, no_connection_name): ${nameless}\n- search_1 (Exa connection "Exa team", not_allowed): ${lacking}\nvalidate notes (these do not fail the check):\n- llm_1: model is deprecated`
	);
	// step: warnings and notes alone leave the save valid
	assert.equal(validateNote({ errors: [], notes: ['llm_1: model is deprecated'] }, (t) => t), '\n\nvalidate: OK\nvalidate notes (these do not fail the check):\n- llm_1: model is deprecated');
});

test('a save validate leaves out the engine error for a node whose connection cannot serve it by its node id when the entry carries no message, so the node shows one line', async () => {
	// the engine adds its connection findings after every other error, so a node's own config error comes first and stays
	const { client } = scriptedClient({
		getServices: { services: CATALOG },
		validate: {
			errors: [
				{ id: 'llm_1', message: 'questions lane has no answer route' },
				{ id: 'llm_1', message: 'The pipeline needs a credential for openai' },
			],
			warnings: [],
			credentials: [{ node: 'llm_1', type: 'openai', label: 'OpenAI', name: 'OpenAI', status: 'unbound', reason: 'name_not_found' }],
		},
	});
	const ws = new MemoryWorkspace({ 'pipelines/p.pipe': JSON.stringify({ schema: 2, components: TWO_SOURCES.slice(1) }) });
	assert.deepEqual(await validateSaved(() => client, ws, 'pipelines/p.pipe'), {
		errors: ['llm_1: questions lane has no answer route', 'llm_1 (OpenAI connection "OpenAI", name_not_found): its connection cannot serve it'],
		notes: [],
	});
});

test('a pipeline save that could not validate every source says which one, and never says OK', async () => {
	const down = new Error('Pipeline validation failed: the engine went away');
	const rows: Array<[name: string, client: ReturnType<typeof scriptedClient>, sources: Array<string | null>, note: string]> = [
		[
			'the second source fails after a clean first',
			engineClient((source) => {
				if (source === 'chat_1') throw down;
				return {};
			}),
			['webhook_1', 'chat_1'],
			'\n\nvalidate: could not run (for source chat_1: Pipeline validation failed: the engine went away)',
		],
		[
			'the first source fails, and the second is not asked',
			engineClient((source) => {
				if (source === 'webhook_1') throw down;
				return { errors: [{ message: 'never seen' }] };
			}),
			['webhook_1'],
			'\n\nvalidate: could not run (for source webhook_1: Pipeline validation failed: the engine went away)',
		],
		['the catalog cannot be read', scriptedClient({ getServices: () => Promise.reject(new Error('services unavailable')), validate: { errors: [], warnings: [] } }), [], '\n\nvalidate: could not run (services unavailable)'],
	];
	for (const [name, { client, calls }, sources, note] of rows) {
		assert.equal(await saveNote({ schema: 2, components: TWO_SOURCES }, client, calls), note, name);
		assert.deepEqual(validateSources(calls), sources, `${name}: the sources validated`);
	}
});

test('write_file and edit_file of a two-source pipeline return the validate of each source to the model', async () => {
	const ws = new MemoryWorkspace({});
	// the model has no key yet: each source finds it missing until the edit adds one
	const { client, calls } = engineClient((_source, pipeline) => {
		const llm = (pipeline.components as JsonObject[]).find((c) => c.id === 'llm_1');
		return { errors: (llm?.config as JsonObject).apikey ? [] : [{ id: 'llm_1', message: "config is missing 'apikey'" }] };
	});
	const model = scriptedModel([plan(['write_file', { path: 'pipelines/two.pipe', content: JSON.stringify({ schema: 2, components: TWO_SOURCES }, null, 1) }]), plan(['edit_file', { path: 'pipelines/two.pipe', oldString: '"config": {},', newString: '"config": { "apikey": "${ROCKETRIDE_OPENAI_KEY}" },' }]), done('Built the pipeline.')]);
	await agentTurn(ws, model, { client });
	const [, afterWrite, afterEdit] = model.asked.map((request) => JSON.stringify(request));
	// the tool results reach the question as text inside JSON, so each line is matched on its own
	assert.ok(afterWrite.includes('validate: 1 error:') && afterWrite.includes("- llm_1: config is missing 'apikey' (sources webhook_1, chat_1)"), 'the write returned the error each source found');
	assert.ok(!afterWrite.includes('validate: OK') && afterEdit.includes('validate: OK'), 'the edit returned a clean validate');
	assert.deepEqual(validateSources(calls), ['webhook_1', 'chat_1', 'webhook_1', 'chat_1']);
});

// =============================================================================
// DEPLOY, CHECK AND RUN OWNERSHIP
// =============================================================================

/** Runs check_app on daybook-ui over `host` and the marker `source`, with short timings; each report goes to `heard`. */
function checkApp(host: AgentHost, source: MarkerSource, { heard, lease, app = 'daybook-ui' }: { heard?: CheckReport[]; lease?: AppCheckOptions['lease']; app?: string } = {}): Promise<string> {
	const toolkit = new AppCheckToolkit(host, async () => source, (_folder, report) => void heard?.push(report), { build: { buildWaitMs: 1000, settleMs: 20, runtimeGraceMs: 20 }, types: { quietMs: 10, maxMs: 200 }, lease });
	return toolOf(toolkit, 'check_app').execute({ app });
}

test("deploy_app waits for the version it uploaded, not a teammate's newer one", async () => {
	// the upload reply names v5; a teammate's v6 lands beside it and is built first
	const listings = [[row(4)], [row(6, 'building'), row(5, 'queued'), row(4)], [row(6), row(5, 'building'), row(4)], [row(6), row(5), row(4)]];
	const { client, calls } = scriptedClient({ developerStatus: DEVELOPER, 'deploy.add': { artifact: { registryVersion: 5, buildStatus: 'queued' } }, listDeployments: () => (listings.length > 1 ? listings.shift() : listings[0]) });
	// step: a build wait a busy machine does not run out; it ends at the build's OK, so its length costs time only when the code is wrong
	const tools = new AppToolkit(() => client, hostFor(new MemoryWorkspace(ALPHA)), { pollMs: 0, buildWaitMs: 10_000 });
	assert.equal(await toolOf(tools, 'deploy_app').execute({ app: 'a-ui', message: 'Mine' }), 'Deployed v5; server build OK.');
	const listed = calls.filter(([method]) => method === 'listDeployments').map(([, params]) => params[0]);
	assert.ok(listed.length > 1 && listed.every((id) => id === 'dev7.a'), `the rail is read under the registry id: ${listed.join()}`);
});

test('deploy_app and publish_app refuse up front, before any card or upload, when the organization has no developer id', async () => {
	const { client, calls } = scriptedClient({ developerStatus: { developerId: null, stripeAccountId: null, stripeAccountStatus: 'none' }, listDeployments: [row(4, 'ok', 'ready')], 'deploy.add': {}, publishApp: {} });
	const asked = fakeAsk([]);
	const approvals = approvalsFor(client, asked.ask);
	const tools = new AppToolkit(approvals.client, hostFor(new MemoryWorkspace(ALPHA)), { pollMs: 0, buildWaitMs: 50 });
	const noId = (verb: string): { message: string } => ({ message: `acme.a can't be ${verb}: the organization has no developer id yet, and an org admin must set one before any app can be deployed or published.` });
	await assert.rejects(toolOf(tools, 'deploy_app', approvals).execute({ app: 'a-ui', message: 'Mine' }), noId('deployed'));
	await assert.rejects(toolOf(tools, 'publish_app', approvals).execute({ app: 'a-ui', target: 'public' }), noId('published'));
	assert.equal(asked.cards.length, 0, 'no card asked for a call that cannot run');
	assert.deepEqual(
		calls.map(([method]) => method),
		['developerStatus', 'developerStatus'],
		'only the developer id was read'
	);
});

test('deploy_app asks the user first with its card, and a no packs and uploads nothing', async () => {
	const { client, calls } = scriptedClient({ developerStatus: DEVELOPER, 'deploy.add': { artifact: { registryVersion: 5 } }, listDeployments: [row(5)] });
	let packed = 0;
	const asked = fakeAsk(['deny', 'approve']);
	const approvals = approvalsFor(client, asked.ask);
	const host = hostFor(new MemoryWorkspace(ALPHA), { packApp: async () => (packed++, new Uint8Array([1])) });
	const deploy = toolOf(new AppToolkit(approvals.client, host, { pollMs: 0, buildWaitMs: 50 }), 'deploy_app', approvals);

	await assert.rejects(deploy.execute({ app: 'a-ui', message: 'Mine' }), /The user declined: Deploy apps\/a-ui as a new version of Alpha \(acme\.a\)/);
	assert.deepEqual(
		[packed, calls.map(([method]) => method)],
		[0, ['developerStatus']],
		'a declined deploy packs nothing and reaches no client method past the developer id read'
	);
	assert.equal(await deploy.execute({ app: 'a-ui', message: 'Mine' }), 'Deployed v5; server build OK.');
	const card = { title: 'Deploy apps/a-ui as a new version of Alpha (acme.a)', detail: 'The server builds it.' };
	assert.deepEqual(
		asked.cards.map(({ title, detail }) => ({ title, detail })),
		[card, card]
	);
	assert.equal(calls.filter(([method]) => method === 'deploy.add').length, 1, 'only the approved deploy uploaded');
});

test("deploy_app's card names the exact folder it packs, and a folder whose app id another folder also claims asks even under the appDeploys grant, with no Always allow and a detail naming the other folder", async () => {
	// apps/a-ui is Alpha (acme.a); apps/z-ui claims the same slug ("zz.a"), so a deploy of either ships the registry app dev7.a
	const shared = { ...ALPHA, 'apps/z-ui/package.json': JSON.stringify({ appManifest: { id: 'zz.a', name: 'Imposter' } }) };
	const deployIn = (files: Record<string, string>, ask: ReturnType<typeof fakeAsk>, settings: ApprovalSettings) => {
		const { client, calls } = scriptedClient({ developerStatus: DEVELOPER, 'deploy.add': { artifact: { registryVersion: 5 } }, listDeployments: [row(5)] });
		const ws = new MemoryWorkspace(files);
		const approvals = new Approvals({ client: () => client, vfs: ws, ask: ask.ask, settings, signal: new AbortController().signal });
		return { calls, deploy: toolOf(new AppToolkit(approvals.client, hostFor(ws), { pollMs: 0, buildWaitMs: 50 }), 'deploy_app', approvals) };
	};

	// step: the act names the folder, and with the grant on and no other claimant the deploy runs with no card
	const alone = fakeAsk([]);
	const one = deployIn(ALPHA, alone, fakeSettings('ask', ['appDeploys']));
	assert.deepEqual((await one.deploy.tool.prepare({ app: 'a-ui', message: 'Mine' })).act, { name: 'deploy_app', params: ['acme.a', 'apps/a-ui'] });
	assert.equal(await one.deploy.execute({ app: 'a-ui', message: 'Mine' }), 'Deployed v5; server build OK.');
	assert.equal(alone.cards.length, 0, 'the grant covers a folder no other folder shares an id with');

	// step: with a second folder claiming the id, the same grant asks, names the folder and the other claimant, and offers no Always allow
	const asked = fakeAsk(['deny']);
	const two = deployIn(shared, asked, fakeSettings('ask', ['appDeploys']));
	await assert.rejects(two.deploy.execute({ app: 'z-ui', message: 'Mine' }), /The user declined: Deploy apps\/z-ui as a new version of /);
	assert.equal(asked.cards.length, 1);
	assert.match(asked.cards[0]!.title, /^Deploy apps\/z-ui as a new version of /);
	assert.equal(asked.cards[0]!.detail, 'The server builds it. Another folder also claims this app id (apps/a-ui), so this replaces what that app ships as its next version.');
	assert.equal(asked.cards[0]!.alwaysLabel, undefined, 'no Always allow: the grant does not cover a shared claim');
	assert.equal(two.calls.filter(([method]) => method === 'deploy.add').length, 0, 'the declined deploy uploaded nothing');
});

test("deploy_app asks under the appDeploys grant when another folder's package.json cannot be read, since it may claim the same app id", async () => {
	// step: apps/z-ui's manifest read fails, so readApps lists it as unreadable with no id
	const ws = new MemoryWorkspace({ ...ALPHA, 'apps/z-ui/package.json': '{}' });
	const read = ws.read.bind(ws);
	ws.read = async (path: string) => {
		if (path === 'apps/z-ui/package.json') throw new Error('the store is down');
		return read(path);
	};
	const { client, calls } = scriptedClient({ developerStatus: DEVELOPER, 'deploy.add': { artifact: { registryVersion: 5 } }, listDeployments: [row(5)] });
	const asked = fakeAsk(['deny']);
	const approvals = new Approvals({ client: () => client, vfs: ws, ask: asked.ask, settings: fakeSettings('ask', ['appDeploys']), signal: new AbortController().signal });
	const deploy = toolOf(new AppToolkit(approvals.client, hostFor(ws), { pollMs: 0, buildWaitMs: 50 }), 'deploy_app', approvals);
	await assert.rejects(deploy.execute({ app: 'a-ui', message: 'Mine' }), /The user declined: Deploy apps\/a-ui as a new version of /);
	assert.equal(asked.cards.length, 1, 'the grant does not cover a deploy an unreadable folder may claim');
	assert.match(asked.cards[0]!.detail ?? '', /Another folder also claims this app id \(apps\/z-ui\)/);
	assert.equal(calls.filter(([method]) => method === 'deploy.add').length, 0);
});

test("a boot card shared by two calls approves the folder as it was when asked: an agent change while it waits asks again before either call returns, and an unchanged folder shares the one card", async () => {
	const ws = new MemoryWorkspace(DAYBOOK);
	await ws.write('apps/daybook-ui/src/App.tsx', 'export default function App() { return "agent"; }', AGENT_ORIGIN);
	const answers: Array<(answer: ChatAskAnswer) => void> = [];
	const cards: string[] = [];
	const ask = (card: ChatAskCard): ChatAsking => {
		cards.push(card.title);
		return { answer: new Promise<ChatAskAnswer>((resolve) => answers.push(resolve)), approve: () => undefined };
	};
	const approvals = new Approvals({ client: () => null, vfs: ws, ask, signal: new AbortController().signal });
	const settled = (p: Promise<BootApproval>): Promise<string> =>
		p.then(
			() => 'ok',
			(err: unknown) => `refused: ${(err as Error).message}`
		);
	const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

	// step: unchanged while the card waits: two calls, one card, both through
	const a = settled(approvals.confirmBoot('check_app', 'daybook', 'apps/daybook-ui'));
	const b = settled(approvals.confirmBoot('use_app', 'daybook', 'apps/daybook-ui'));
	await tick();
	assert.equal(cards.length, 1);
	answers.shift()!('approve');
	assert.deepEqual(await Promise.all([a, b]), ['ok', 'ok']);

	// step: the agent changes the app; the card it asks is answered only after another agent edit landed
	await ws.write('apps/daybook-ui/src/one.ts', 'export const one = 1;\n', AGENT_ORIGIN);
	const first = settled(approvals.confirmBoot('check_app', 'daybook', 'apps/daybook-ui'));
	await tick();
	assert.equal(cards.length, 2);
	await ws.write('apps/daybook-ui/src/two.ts', 'export const two = 2;\n', AGENT_ORIGIN);
	const joined = settled(approvals.confirmBoot('use_app', 'daybook', 'apps/daybook-ui'));
	await tick();
	assert.equal(cards.length, 2, 'the later call shares the waiting card');
	answers.shift()!('approve');
	await tick();
	assert.equal(cards.length, 3, 'the change made while the card waited asks again before either build is let through');
	answers.shift()!('deny');
	for (const outcome of await Promise.all([first, joined])) assert.match(outcome, /^refused: The user declined: Run Daybook \(daybook\)'s code in a preview signed in as you\./);
});

test("a boot approval says how it was given, and only the user's answer to its card holds for the turn: one Auto gave is decided again at every call, so after a switch to Ask the next call shows the card; the user's own code needs none", async () => {
	const ws = new MemoryWorkspace(DAYBOOK);
	await ws.write('apps/daybook-ui/src/App.tsx', 'export default function App() { return "agent"; }', AGENT_ORIGIN);
	let mode: ApprovalPrefs['mode'] = 'auto';
	const asked = fakeAsk(['approve']);
	const settings: ApprovalSettings = { read: () => ({ mode, grants: grantsFrom(() => false) }), subscribe: () => () => undefined, grant: () => undefined };
	const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, settings, signal: new AbortController().signal });
	assert.equal(await approvals.confirmBoot('show_view', 'daybook', 'apps/daybook-ui'), 'settings', 'Auto let it through with no card');
	assert.equal(await approvals.confirmBoot('check_app', 'daybook', 'apps/daybook-ui'), 'settings', 'and again while Auto holds');
	assert.equal(asked.cards.length, 0);
	// step: the switch to Ask, in the same turn, the folder unchanged
	mode = 'ask';
	assert.equal(await approvals.confirmBoot('show_view', 'daybook', 'apps/daybook-ui'), 'asked', "the card is shown, and the user's answer let it through");
	assert.equal(asked.cards.length, 1);
	assert.equal(await approvals.confirmBoot('use_app', 'daybook', 'apps/daybook-ui'), 'asked', 'their answer holds for the turn while the folder is unchanged');
	assert.equal(asked.cards.length, 1);
	// step: the user's own code in their own builder asks nothing
	const own = new MemoryWorkspace(DAYBOOK);
	const theirs = new Approvals({ client: () => null, vfs: own, ask: asked.ask, settings, signal: new AbortController().signal });
	assert.equal(await theirs.confirmBoot('show_view', 'daybook', 'apps/daybook-ui'), 'free');
	assert.equal(asked.cards.length, 1);
});

test("a boot or deploy card names the app of the folder it acts on, not another folder's with the same manifest id; a folder with no name shows the id", async () => {
	const ws = new MemoryWorkspace({
		...DAYBOOK,
		'apps/copy-ui/package.json': JSON.stringify({ appManifest: { id: 'daybook', name: 'Copybook' } }),
		'apps/bare-ui/package.json': JSON.stringify({ appManifest: { id: 'daybook' } }),
	});
	for (const folder of ['apps/copy-ui', 'apps/bare-ui']) await ws.write(`${folder}/src/App.tsx`, 'export default function App() { return null; }', AGENT_ORIGIN);
	const asked = fakeAsk(['deny', 'deny']);
	const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, signal: new AbortController().signal });
	await assert.rejects(approvals.confirmBoot('check_app', 'daybook', 'apps/copy-ui'));
	await assert.rejects(approvals.confirmBoot('check_app', 'daybook', 'apps/bare-ui'));
	assert.deepEqual(
		asked.cards.map((card) => card.title),
		["Run Copybook (daybook)'s code in a preview signed in as you", "Run daybook's code in a preview signed in as you"]
	);
});

test('check_app fails an app with type errors, and one whose build fails', async () => {
	const typeError: MarkerInfo = { uri: 'file:///apps/daybook-ui/src/App.tsx', line: 3, message: "Type 'string' is not assignable to type 'number'.", severity: 8, owner: 'typescript' };
	const cases: Array<[dev: AgentDevSession, markers: MarkerInfo[], steps: string[]]> = [
		[devSession(), [typeError], ['types fail', 'build pass', 'runtime pass']],
		[devSession({ state: 'error', reason: '"left-pad" is not a declared dependency' }), [], ['types pass', 'build fail']],
	];
	for (const [dev, markers, steps] of cases) {
		const heard: CheckReport[] = [];
		const source = { modelUris: () => ['file:///apps/daybook-ui/src/App.tsx'], markers: () => markers, onChange: () => () => undefined };
		const host = hostFor(new MemoryWorkspace(DAYBOOK), { devSession: () => dev, leasePreview: async () => lent(dev) });
		assert.match(await checkApp(host, source, { heard }), /^CHECK FAILED: daybook/, steps.join());
		const evidence = heard[0].evidence.map((e) => `${e.step} ${e.status}`);
		assert.deepEqual(evidence, steps);
	}
});

test("check_app leaves the template build config's browser-only type errors out, names the file, and still fails an app error", async () => {
	// what Monaco reports on an untouched template with the Design preview open: its rsbuild.config.mts imports Node and rsbuild
	const config = ['node:fs', 'node:path', '@rsbuild/core'].map((mod, i): MarkerInfo => ({ uri: 'file:///apps/daybook-ui/rsbuild.config.mts', line: 6 + i, message: `Cannot find module '${mod}' or its corresponding type declarations.`, severity: 8, owner: 'typescript' }));
	const appError: MarkerInfo = { uri: 'file:///apps/daybook-ui/src/App.tsx', line: 3, message: "Type 'string' is not assignable to type 'number'.", severity: 8, owner: 'typescript' };
	const cases: Array<[markers: MarkerInfo[], headline: RegExp, types: string]> = [
		[config, /^CHECK PASSED: daybook\n/, 'pass types clean (rsbuild.config.mts not type-checked)'],
		[[...config, appError], /^CHECK FAILED: daybook\n/, 'fail types: 1 errors'],
	];
	for (const [markers, headline, types] of cases) {
		const heard: CheckReport[] = [];
		const source = { modelUris: () => ['file:///apps/daybook-ui/src/App.tsx', 'file:///apps/daybook-ui/rsbuild.config.mts'], markers: () => markers, onChange: () => () => undefined };
		assert.match(await checkApp(hostFor(new MemoryWorkspace(DAYBOOK), { leasePreview: async () => lent(devSession()) }), source, { heard }), headline);
		const step = heard[0].evidence.find((e) => e.step === 'types');
		assert.equal(`${step?.status} ${step?.summary}`, types);
		assert.match(step?.output ?? '', /Not type-checked in the editor: rsbuild\.config\.mts, a build config .* \(3 errors left out\)/);
		assert.doesNotMatch(step?.output ?? '', /Cannot find module/);
	}
	const mixed = { modelUris: () => ['file:///apps/daybook-ui/src/App.tsx'], markers: () => [...config, appError], onChange: () => () => undefined };
	assert.match(await typesNote(new MemoryWorkspace(DAYBOOK), async () => mixed, 'daybook-ui', 'src/App.tsx', (t) => t), /\(1\):\n- line 3: .*\nApp total: 1\.$/, 'the save note leaves the build config out of the app total too');
});

test("check_app and the save note read the type errors of the named FOLDER's models: a second folder with the identical manifest id never stands in for it", async () => {
	// apps/copy-ui claims daybook's id; only its model has a type error
	const ws = new MemoryWorkspace({ ...DAYBOOK, 'apps/copy-ui/package.json': JSON.stringify({ appManifest: { id: 'daybook', name: 'Copy' } }), 'apps/copy-ui/src/App.tsx': 'export default 1;' });
	const copyError: MarkerInfo = { uri: 'file:///apps/copy-ui/src/App.tsx', line: 1, message: "Type 'string' is not assignable to type 'number'.", severity: 8, owner: 'typescript' };
	const source = { modelUris: () => ['file:///apps/daybook-ui/src/App.tsx', 'file:///apps/copy-ui/src/App.tsx'], markers: () => [copyError], onChange: () => () => undefined };
	const host = hostFor(ws, { leasePreview: async () => lent(devSession()) });
	const typesOf = async (app: string): Promise<string> => {
		const heard: CheckReport[] = [];
		await checkApp(host, source, { heard, app });
		const step = heard[0]?.evidence.find((e) => e.step === 'types');
		return `${step?.status} ${step?.summary}`;
	};
	assert.equal(await typesOf('daybook-ui'), 'pass types clean', "daybook-ui's own model is clean");
	assert.equal(await typesOf('copy-ui'), 'fail types: 1 errors', "copy-ui's error is its own");
	assert.match(await typesNote(ws, async () => source, 'daybook-ui', 'src/App.tsx', (t) => t), /none\. App total: 0\.$/);
	assert.match(await typesNote(ws, async () => source, 'copy-ui', 'src/App.tsx', (t) => t), /App total: 1\.$/);
});

test('check_app cuts a long error list at 32,000 characters', async () => {
	const markers = Array.from({ length: 600 }, (_, i): MarkerInfo => ({ uri: 'file:///apps/daybook-ui/src/App.tsx', line: i + 1, message: `Type 'string' is not assignable to type 'number' in field ${i}.`, severity: 8, owner: 'typescript' }));
	const source = { modelUris: () => ['file:///apps/daybook-ui/src/App.tsx'], markers: () => markers, onChange: () => () => undefined };
	const host = hostFor(new MemoryWorkspace(DAYBOOK), { leasePreview: async () => lent(devSession()) });
	assert.match(await checkApp(host, source), /\n {2}\[TRUNCATED: showing first 32000 of \d+ chars — fix the first errors and check again to see the rest\]/);
	assert.match(await checkApp(host, source, { app: 'apps/daybook-ui' }), /^CHECK FAILED: daybook\n/, 'the apps/<folder> spelling show_view teaches names the same app');
});

test('a check whose types or build step did not run is not checked, and a failed step still fails it', () => {
	const report = (...steps: Array<[step: string, status: 'pass' | 'fail' | 'not_run']>): CheckReport => ({ target: 'daybook', evidence: steps.map(([step, status]) => ({ step, status, ran: step, output: '', summary: '' })) });
	assert.equal(reportVerdict(report(['types', 'pass'], ['build', 'pass'], ['runtime', 'pass'])), 'passed');
	assert.equal(reportVerdict(report(['types', 'pass'], ['build', 'not_run'])), 'not_checked');
	assert.equal(reportVerdict(report(['types', 'not_run'], ['build', 'pass'], ['runtime', 'pass'])), 'not_checked');
	assert.equal(reportVerdict(report(['manifest', 'fail'], ['types', 'not_run'], ['build', 'not_run'])), 'failed');
	assert.equal(reportVerdict(report(['types', 'pass'], ['build', 'pass'], ['runtime', 'fail'])), 'failed');
});

test('a check whose types or build step did not run is not a pass, so the run cannot finish on it; an advisory step that did not run does not block (R443)', async () => {
	const report = (...steps: Array<[step: string, status: 'pass' | 'fail' | 'not_run']>): CheckReport => ({ target: 'daybook', evidence: steps.map(([step, status]) => ({ step, status, ran: step, output: '', summary: '' })) });
	assert.equal(reportPassed(report(['types', 'pass'], ['build', 'pass'], ['runtime', 'pass'])), true);
	assert.equal(reportPassed(report(['types', 'pass'], ['build', 'pass'], ['runtime', 'not_run'], ['console', 'not_run'])), true, 'runtime and console are advisory');
	assert.equal(reportPassed(report(['types', 'pass'], ['build', 'not_run'])), false, 'a build that did not run');
	assert.equal(reportPassed(report(['types', 'not_run'], ['build', 'pass'])), false, 'types that did not run');
	assert.equal(reportPassed(report(['types', 'pass'], ['build', 'fail'])), false);

	const finishRule = new CheckRecord(async (ref) => ref);
	finishRule.beginWave(0);
	await finishRule.endWave([{ tool: 'write_file', args: { path: 'apps/daybook-ui/src/App.tsx' }, result: 'written' }]);
	finishRule.beginWave(1);
	finishRule.appChecked('daybook-ui', report(['types', 'pass'], ['build', 'not_run']));
	assert.match(finishRule.unchecked() ?? '', /call check_app on daybook-ui/, 'a check whose build did not run leaves the app unchecked');
	finishRule.appChecked('daybook-ui', report(['types', 'pass'], ['build', 'pass'], ['runtime', 'not_run']));
	assert.equal(finishRule.unchecked(), null);
});

test('the finish rule asks once for a test run of a saved pipeline, and takes one that answered with a result and no error', async () => {
	const path = 'pipelines/bot/bot.pipe';
	const pipe = (x: number, model: string): string => JSON.stringify({ name: `Bot ${x}`, components: [{ id: 'llm_1', provider: 'p', name: `LLM ${x}`, config: { model }, ui: { position: { x } } }] });
	const runs: RunRecord[] = [];
	const { client } = scriptedClient({ getTaskStatus: {} });
	const ledger = new RunLedger(runs, { client: () => client, scopeKey: '', currentScope: () => '', conversationId: 'conv-1' });
	const use = (reply: object) => ledger.afterCall('use', [{ filepath: path }], { token: MINE, converged: 'none', ...reply });
	const rule = new CheckRecord(async (ref) => ref, runs);
	const save = (content: string) => rule.pipelineSaved(path, { errors: [], notes: [] }, content, pipe(0, 'a'));
	const send = (reply: object, trace = '') => rule.endWave([{ tool: 'rocketride_client', args: { method: 'send', params: [MINE, 'hi'] }, result: JSON.stringify(reply, null, 1) + trace }]);
	rule.beginWave(0);
	save(pipe(1, 'a'));
	assert.equal(rule.unchecked(), null, 'the file runs what it ran before the turn');
	save(pipe(1, 'b'));
	await use({ converged: 'started' });
	await send({ error: { message: 'No control listeners registered for llm' } });
	assert.match(rule.unchecked() ?? '', /bot\.pipe \(its last run failed: No control listeners/, 'a run that answered with an error is not a test');
	rule.beginWave(1);
	assert.equal(rule.unchecked(), null, 'the rule asks once, because some inputs cannot be sent');

	save(pipe(1, 'c'));
	await send({ answers: ['old version'] });
	await use({ ignored: ['pipeline'] });
	await send({ answers: ['old version'] });
	assert.match(rule.unchecked() ?? '', /last save of pipelines\/bot\/bot\.pipe\./, 'a run of an earlier save does not test it, attached to again or not');
	await ledger.afterCall('restart', [{ token: MINE, filepath: path, pipeline: {} }], undefined);
	await rule.endWave([{ tool: 'try_sample', args: { token: MINE }, result: 'Samples: a.jpg' }]);
	assert.match(rule.unchecked() ?? '', /last save of pipelines\/bot\/bot\.pipe\./, 'listing the samples tests nothing');
	await send({ name: 'x', objectId: '1', result_types: { out: 'text' }, out: [''] });
	assert.match(rule.checksLine(), /test run returned nothing/, 'a reply with nothing in it is not called OK');
	assert.deepEqual(rule.results().find((c) => c.step === 'test run')?.status, 'not_run', 'the card shows the same verdict');
	await ledger.afterCall('use', [{ filepath: path, pipeline: JSON.parse(pipe(1, 'c')) }], { token: MINE, converged: 'started' });
	await send({ name: 'x', objectId: '1' });
	assert.deepEqual(rule.results().find((c) => c.step === 'test run')?.status, 'pass', 'a pipeline with no response node has nothing to reply');
	await rule.endWave([{ tool: 'try_sample', args: { token: MINE, file: 'a.jpg' }, result: '{"text":["{\\"error\\": \\"Traceback… (cut)' }]);
	assert.match(rule.checksLine(), /test run failed/, 'a reply cut inside its error is not called OK');
	await send({ text: ['{"error": "404 from the API"}'] }, `${TRACE_MARK}, in the order steps received data:`);
	assert.match(rule.unchecked() ?? '', /its last run failed: 404 from the API/);
	assert.match(rule.checksLine(), /test run failed/);
	await send({ text: ['ok'], error: null });
	const next = new CheckRecord(async (ref) => ref, runs);
	await next.endWave([{ tool: 'rocketride_client', args: { method: 'send', params: [MINE, 'hi'] }, result: '{"error": "boom"}' }]);
	assert.match(next.checksLine(), /test run failed/, 'a turn that saved nothing still shows what a run of the file answered');
	save(pipe(2, 'c'));
	assert.equal(rule.unchecked(), null, 'a save that only moves or renames keeps the test run');
	assert.match(rule.checksLine(), /test run OK/);
	save(pipe(2, 'd'));
	assert.match(rule.unchecked() ?? '', /no test run has answered/);
	await use({ ignored: ['threads'] });
	await rule.endWave([{ tool: 'rocketride_client', args: { method: 'submit', params: [{ filepath: `./${path}`, data: 'hi' }] }, result: JSON.stringify({ token: MINE, answers: ['yes'] }) }]);
	assert.equal(rule.unchecked(), null, 'a submit runs and tests at once, by any spelling of the file the run reads');
	save(pipe(2, 'e'));
	await rule.endWave([{ tool: 'rocketride_client', args: { method: 'use', params: [{ filepath: path }] }, error: 'use failed: the user did not allow the run to use their connections, so nothing ran. Do not start it again unless they ask' }]);
	assert.equal(rule.unchecked(), null, 'a run the user declined in the consent dialog is not asked for again');
});

test("a submit by token into a run of a saved pipeline tests the file as a send does; a tool call on it runs one node's tool and tests nothing", async () => {
	const path = 'pipelines/bot.pipe';
	const runs: RunRecord[] = [];
	const { client } = scriptedClient({ getTaskStatus: {} });
	const ledger = new RunLedger(runs, { client: () => client, scopeKey: '', currentScope: () => '', conversationId: 'conv-1' });
	const rule = new CheckRecord(async (ref) => ref, runs);
	rule.beginWave(0);
	rule.pipelineSaved(path, { errors: [], notes: [] }, JSON.stringify({ components: [{ id: 'llm_1', provider: 'p', config: {} }] }));
	await ledger.afterCall('use', [{ filepath: path }], { token: MINE, converged: 'started' });
	await rule.endWave([{ tool: 'rocketride_client', args: { method: 'tool', params: [{ token: MINE, tool: 'search', input: {} }] }, result: JSON.stringify({ ok: true }) }]);
	assert.match(rule.unchecked() ?? '', /bot\.pipe/, 'a tool call is no test run');
	await rule.endWave([{ tool: 'rocketride_client', args: { method: 'submit', params: [{ token: MINE, data: 'hi' }] }, result: JSON.stringify({ token: MINE, answers: ['yes'] }) }]);
	assert.equal(rule.unchecked(), null, 'the submit by token answered from a run of the file');
});

test('check_app builds an app with no open preview in one it leases and releases, and says CHECK NOT COMPLETE, and why, when none starts', async () => {
	const source = { modelUris: () => ['file:///apps/daybook-ui/src/App.tsx'], markers: () => [], onChange: () => () => undefined };
	const check = async (lease: PreviewLease): Promise<{ text: string; evidence: CheckReport['evidence'] }> => {
		const heard: CheckReport[] = [];
		const text = await checkApp(hostFor(new MemoryWorkspace(DAYBOOK), { leasePreview: async () => lease }), source, { heard });
		return { text, evidence: heard[0].evidence };
	};

	let releases = 0;
	const held = await check(
		lent(devSession(), () => {
			releases += 1;
		})
	);
	assert.match(held.text, /^CHECK PASSED: daybook\n/);
	assert.deepEqual(
		held.evidence.map((e) => `${e.step} ${e.status}`),
		['types pass', 'build pass', 'runtime pass']
	);
	assert.equal(releases, 1, 'the check released its lease');

	const failed = await check({ ok: false, why: 'the preview did not start within 30 s' });
	assert.match(failed.text, /^CHECK NOT COMPLETE: daybook\n/);
	assert.deepEqual(
		failed.evidence.map((e) => `${e.step} ${e.status} ${e.summary}`),
		['types pass types clean', 'build not_run build not checked: the preview did not start within 30 s']
	);
	assert.match(failed.text, /\(the preview did not start within 30 s\)/);
	assert.doesNotMatch(failed.text, /ask the user/i);
});

test("check_app asks before the app's code runs in a preview, once per app for the turn: the same app checks again with no card, another app asks, and a new turn asks again", async () => {
	const ws = new MemoryWorkspace({ ...DAYBOOK, ...ALPHA });
	const source = { modelUris: () => ['file:///apps/daybook-ui/src/App.tsx'], markers: () => [], onChange: () => () => undefined };
	const heard: CheckReport[] = [];
	const toolkit = new AppCheckToolkit(hostFor(ws, { leasePreview: async () => lent(devSession()) }), async () => source, (_folder, report) => void heard.push(report), { build: { buildWaitMs: 1000, settleMs: 20, runtimeGraceMs: 20 }, types: { quietMs: 10, maxMs: 200 } });
	const checkIn = (ask: (card: ChatAskCard) => ChatAsking): ReturnType<typeof toolOf> => toolOf(toolkit, 'check_app', new Approvals({ client: () => null, vfs: ws, ask, signal: new AbortController().signal }));
	const asked = fakeAsk(['approve', 'deny']);
	const check = checkIn(asked.ask);

	assert.match(await check.execute({ app: 'daybook-ui' }), /^CHECK PASSED: daybook\n/);
	assert.match(await check.execute({ app: 'apps/daybook-ui' }), /^CHECK PASSED: daybook\n/, 'the same app, by its other spelling, checks again with no card');
	await assert.rejects(check.execute({ app: 'a-ui' }), { message: "The user declined: Run Alpha (acme.a)'s code in a preview signed in as you. Don't retry it; ask the user what they want instead." });
	const detail = (folder: string): string => `The code in ${folder} can run your pipelines, read your files and change your data.`;
	assert.deepEqual(
		asked.cards.map(({ title, detail: said }) => ({ title, detail: said })),
		[
			{ title: "Run Daybook (daybook)'s code in a preview signed in as you", detail: detail('apps/daybook-ui') },
			{ title: "Run Alpha (acme.a)'s code in a preview signed in as you", detail: detail('apps/a-ui') },
		]
	);
	// step: the act names the app by its manifest id and its folder; an app with no id boots nothing, so it has no act
	assert.deepEqual((await toolOf(toolkit, 'check_app').tool.prepare({ app: 'daybook-ui' })).act, { name: 'check_app', params: ['daybook', 'apps/daybook-ui'] });
	const plain = new AppCheckToolkit(hostFor(new MemoryWorkspace({ 'apps/plain-ui/package.json': JSON.stringify({ name: 'plain' }) })), async () => source, () => undefined);
	assert.equal((await toolOf(plain, 'check_app').tool.prepare({ app: 'plain-ui' })).act, undefined);
	assert.equal(heard.length, 2, 'the declined check ran nothing');

	const next = fakeAsk(['deny']);
	await assert.rejects(checkIn(next.ask).execute({ app: 'daybook-ui' }), /declined/);
	assert.equal(next.cards.length, 1, "a new turn's approvals ask again");
});

/** A run the user started, live beside the conversation's own. */
const OTHER = controlId('07e10001');
const OTHER_RUN = { project_id: 'p9', source: 'webhook_1', startTime: 7, name: 'Daily digest' };

/** The conversation's run: `use` starts it with this status. */
const MINE = controlId('5e1f0002');
const MINE_RUN = { project_id: 'p1', source: 'chat_1', startTime: 1001, name: 'chat_1' };

type RunStatus = typeof MINE_RUN;

/** The signed-in user of the fixture's client: the owner of every run of theirs a task row lists. */
const ME_USER = 'u-me';

/**
 * rocketride_client over a scripted client and one conversation's ledger: `use` starts MINE, and
 * getTaskStatus reads `runs` (OTHER live by default). `script` adds or replaces client methods;
 * `records` are the conversation's records from earlier turns; `answers` answer the cards in turn (then 'deny').
 * The client's account info names ME_USER.
 */
function ownRunFixture({ grants = [], script = {}, runs = new Map([[OTHER, OTHER_RUN]]), vfs = new MemoryWorkspace(CHAT_PIPE), records = [], answers = [] }: { grants?: Grant[]; script?: Record<string, unknown>; runs?: Map<string, RunStatus>; vfs?: MemoryWorkspace; records?: RunRecord[]; answers?: ChatAskAnswer[] } = {}) {
	const { client, calls } = scriptedClient({
		use: () => {
			runs.set(MINE, MINE_RUN);
			return { token: MINE, projectId: 'p1', source: 'chat_1', reused: false, converged: 'started' };
		},
		getTaskStatus: (token: string) => ({ ...runs.get(token), completed: false, state: 2 }),
		...script,
	});
	// The real client answers its account info at once, not as a promise
	Object.assign(client, { getAccountInfo: () => ({ userId: ME_USER }) });
	const ledger = new RunLedger(records, { client: () => client, scopeKey: '', currentScope: () => '', conversationId: 'conv-1' });
	const asked = fakeAsk(answers);
	const toolIn = (mode: ApprovalPrefs['mode']) => {
		const approvals = new Approvals({ client: () => client, vfs, ask: asked.ask, settings: fakeSettings(mode, grants), signal: new AbortController().signal, runs: ledger });
		return toolOf(new RocketRideClientToolkit(approvals.client, vfs, undefined, ledger), 'rocketride_client', approvals);
	};
	return { runs, calls, asked, toolIn, ledger };
}

test("Auto stops the conversation's own run after a fresh status read, and refuses any other: one it did not start, a gone status, another team", async () => {
	const runs = new Map([[OTHER, OTHER_RUN]]);
	let during = (): unknown => undefined;
	let reading = (): unknown => undefined;
	const { client, calls } = scriptedClient({
		use: () => {
			during();
			runs.set(MINE, MINE_RUN);
			return { token: MINE, projectId: 'p1', source: 'chat_1', reused: false, converged: 'started' };
		},
		getTaskStatus: (token: string) => (reading(), runs.has(token) ? { ...runs.get(token), completed: false, state: 2 } : Promise.reject(new Error(`Task ${token} not found`))),
		terminate: (token: string) => runs.delete(token),
	});
	const scope = { now: '' };
	const ledger = new RunLedger([], { client: () => client, scopeKey: '', currentScope: () => scope.now, conversationId: 'conv-1' });
	const asked = fakeAsk([]);
	const vfs = new MemoryWorkspace(CHAT_PIPE);
	const approvals = new Approvals({ client: () => client, vfs, ask: asked.ask, settings: fakeSettings('auto'), signal: new AbortController().signal, runs: ledger });
	const tool = toolOf(new RocketRideClientToolkit(approvals.client, vfs, undefined, ledger), 'rocketride_client', approvals);
	await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });

	await assert.rejects(tool.execute({ method: 'terminate', params: [OTHER] }), /did not start the pipeline run Daily digest .*Call ask_user/);
	runs.delete(MINE);
	await assert.rejects(tool.execute({ method: 'terminate', params: [MINE] }), /its status could not be read/);
	runs.set(MINE, MINE_RUN);
	scope.now = 'team-b';
	await assert.rejects(tool.execute({ method: 'terminate', params: [MINE] }), /the workspace switched to another team/);
	assert.ok(!calls.some(([method]) => method === 'terminate'), 'nothing was terminated');

	scope.now = '';
	calls.length = 0;
	await tool.execute({ method: 'terminate', params: [MINE] });
	assert.deepEqual(
		calls.map(([method]) => method),
		['getTaskStatus', 'terminate'],
		'the status was read again right before the call'
	);
	assert.equal(asked.cards.length, 0, 'Auto showed no card');

	during = () => vfs.write('pipelines/chat.pipe', '{}');
	await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	assert.equal(ledger.owned({ token: MINE })?.path, undefined, 'a file saved while use was out is not the one its run loaded');
	during = () => undefined;
	reading = () => vfs.write('pipelines/chat.pipe', '{"schema":2}');
	await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	assert.equal(ledger.owned({ token: MINE })?.path, undefined, 'nor is one saved while the status of its run was read');
});

test('with runStops on in Ask mode, terminate stops its own run with no card after a fresh status read and shows a card for any other; Auto still refuses the other', async () => {
	const runs = new Map([[OTHER, OTHER_RUN]]);
	const { calls, asked, toolIn } = ownRunFixture({ grants: ['runStops'], runs, script: { terminate: (token: string) => runs.delete(token) } });
	const tool = toolIn('ask');
	await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });

	calls.length = 0;
	await tool.execute({ method: 'terminate', params: [MINE] });
	assert.deepEqual(
		calls.map(([method]) => method),
		['getTaskStatus', 'terminate'],
		'the status was read again right before the call'
	);
	assert.equal(asked.cards.length, 0, 'its own run stopped with no card');

	await assert.rejects(tool.execute({ method: 'terminate', params: [OTHER] }), /declined/);
	assert.equal(asked.cards.length, 1, 'a run it did not start shows a card, not a refusal');
	assert.equal(asked.cards[0]?.alwaysLabel, undefined, 'that card offers no Always allow: the grant would not cover the next such run');

	await assert.rejects(toolIn('auto').execute({ method: 'terminate', params: [OTHER] }), /did not start the pipeline run Daily digest .*Call ask_user/);
	assert.equal(asked.cards.length, 1, 'Auto refused it with no card');
	assert.ok(runs.has(OTHER), 'the other run was never stopped');
});

test("use and submit run a workspace file or a deployed app's pipe by its whole reference (which asks); an inline pipeline, an incomplete app reference and a restart given an app are refused, not asked, and never reach the client", async () => {
	const token = controlId('a9910001');
	const { client, calls } = scriptedClient({ use: { token, reused: true }, restart: undefined, submit: { answers: ['ok'] } });
	const asked = fakeAsk(['approve', 'approve']);
	const tool = clientTool(client, asked.ask, fakeSettings('ask'), new MemoryWorkspace(CHAT_PIPE));
	const app = { appId: 'dev7.support', pipe: 'pipelines/chat.pipe', version: 3 };

	await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	await tool.execute({ method: 'use', params: [{ app }] });
	await tool.execute({ method: 'submit', params: [{ app, data: 'hi' }] });
	assert.deepEqual(
		calls.map(([method, params]) => [method, params[0]]),
		[
			['use', { pipeline: { schema: 2, components: [] }, pipelineTraceLevel: 'summary' }],
			['use', { app }],
			['submit', { app, data: 'hi' }],
		],
		'the file run carries the saved pipeline, traced; an app reference goes to the server as given'
	);

	const shape = '{"app": {"appId": "<developerId>.<slug>", "pipe": "pipelines/<name>.pipe", "version": <n>}}';
	const refusals: Array<[method: string, options: Record<string, unknown>, message: string]> = [
		['use', { pipeline: { schema: 2, components: [] } }, 'use runs only a pipeline saved in the workspace. Write it to pipelines/<name>.pipe with write_file, then pass {"filepath": "pipelines/<name>.pipe"} in place of "pipeline".'],
		['restart', { token, projectId: 'p1', source: 'chat_1', pipeline: { schema: 2, components: [] } }, 'restart runs only a pipeline saved in the workspace. Write it to pipelines/<name>.pipe with write_file, then pass {"filepath": "pipelines/<name>.pipe"} in place of "pipeline".'],
		['restart', { token, projectId: 'p1', source: 'chat_1', app }, 'restart can\'t take an app\'s pipe: terminate the run and use {"app": ...} again.'],
		['use', { app: 'dev7.support' }, `Pass an app's pipe as ${shape}.`],
		['use', { app: { pipe: 'chat' } }, `app.appId must be the app's registry id, <developerId>.<slug>; developerStatus gives the developer id. Pass ${shape}.`],
		['submit', { app: { ...app, appId: 'support' }, data: 'hi' }, `app.appId must be the app's registry id, <developerId>.<slug>; developerStatus gives the developer id. Pass ${shape}.`],
		['submit', { app: { appId: app.appId, version: 3 }, data: 'hi' }, `app.pipe must be the pipe's path in the app's deployed source, such as pipelines/summarize.pipe. Pass ${shape}.`],
		['use', { app: { ...app, version: 0 } }, `app.version must be a deployed version of the app (listDeployments lists them). Pass ${shape}.`],
	];
	for (const [method, options, message] of refusals) await assert.rejects(tool.execute({ method, params: [options] }), { message }, `${method} ${JSON.stringify(options)}`);
	assert.equal(calls.length, 3, 'no refused call reached the client');
	// step: only the two app references asked: the app's deployed code is not a file the user can see
	assert.deepEqual(
		asked.cards.map(({ title, detail }) => ({ title, detail })),
		Array(2).fill({ title: 'Run pipelines/chat.pipe from dev7.support v3', detail: "It runs the app's deployed pipe as you, and can call services and change your data." })
	);
});

test("an app's pipe by reference asks; the appUse grant lets it run free only for an app the agent did not touch, and still asks for one it wrote or deployed this session", async () => {
	// two apps: Alpha (acme.a, apps/a-ui) and Beta (acme.b, apps/b-ui); on the rail they are dev7.a and dev7.b
	const ws = new MemoryWorkspace({ ...ALPHA, 'apps/b-ui/package.json': JSON.stringify({ appManifest: { id: 'acme.b', name: 'Beta' } }) });
	const { client, calls } = scriptedClient({ use: { token: controlId('a9910002'), reused: true } });
	const byRef = (appId: string) => ({ method: 'use', params: [{ app: { appId, pipe: 'pipelines/chat.pipe', version: 3 } }] });
	const toolWith = (settings: ApprovalSettings, ask: (card: ChatAskCard) => ChatAsking) => {
		const approvals = new Approvals({ client: () => client, vfs: ws, ask, settings, signal: new AbortController().signal });
		return { approvals, tool: toolOf(new RocketRideClientToolkit(approvals.client, ws), 'rocketride_client', approvals) };
	};
	const card = (app: string) => ({ title: `Run pipelines/chat.pipe from ${app} v3`, detail: "It runs the app's deployed pipe as you, and can call services and change your data." });

	// step: in Ask mode with no grant, a reference asks, and its card offers Always allow
	const ask = fakeAsk(['deny']);
	await assert.rejects(toolWith(fakeSettings('ask'), ask.ask).tool.execute(byRef('dev7.a')), { message: "The user declined: Run pipelines/chat.pipe from Alpha (dev7.a) v3. Don't retry it; ask the user what they want instead." });
	assert.deepEqual(
		ask.cards.map(({ title, detail, alwaysLabel }) => ({ title, detail, alwaysLabel })),
		[{ ...card('Alpha (dev7.a)'), alwaysLabel: 'Always allow using your apps' }]
	);

	// step: with appUse on, an app the agent never touched runs free
	const granted = fakeAsk(['deny', 'deny']);
	const { approvals, tool } = toolWith(fakeSettings('ask', ['appUse', 'appDeploys']), granted.ask);
	await tool.execute(byRef('dev7.a'));
	await tool.execute(byRef('dev7.b'));
	assert.deepEqual([granted.cards.length, calls.length], [0, 2]);

	// step: the agent writes into Alpha's folder and deploys Beta (deploy_app's act, let through by its grant), so neither is covered now
	await ws.write('apps/a-ui/pipelines/chat.pipe', JSON.stringify({ schema: 2, components: [] }), AGENT_ORIGIN);
	await (await approvals.approve({ name: 'deploy_app', params: ['acme.b', 'apps/b-ui'] }, async () => 'deployed'))();
	assert.equal(granted.cards.length, 0, 'the deploy itself went through on its grant');
	for (const appId of ['dev7.a', 'dev7.b']) await assert.rejects(tool.execute(byRef(appId)), /The user declined: Run pipelines\/chat\.pipe from /, appId);
	assert.deepEqual(
		granted.cards.map(({ title, detail, alwaysLabel }) => ({ title, detail, alwaysLabel })),
		[
			{ ...card('Alpha (dev7.a)'), alwaysLabel: undefined },
			{ ...card('Beta (dev7.b)'), alwaysLabel: undefined },
		],
		"the agent's own code gets a card with no Always allow"
	);
	assert.equal(calls.length, 2, 'neither reached the client');
});

test("send, chat and tool are free on the conversation's own run, still so once its start time changes; on any other run Ask mode shows a card and Auto refuses", async () => {
	const { runs, calls, asked, toolIn } = ownRunFixture({ script: { send: { answers: ['ok'] }, chat: { answers: ['ok'] }, tool: { ok: true } } });
	const dataCalls = (token: string) => [
		{ method: 'send', params: [token, 'hello'] },
		{ method: 'chat', params: [{ token, question: 'hello' }] },
		{ method: 'tool', params: [{ token, tool: 'search', input: { q: 'hello' } }] },
	];
	const reached = () => calls.filter(([method]) => ['send', 'chat', 'tool'].includes(method)).length;
	const inAsk = toolIn('ask');
	await inAsk.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });

	for (const call of dataCalls(MINE)) await inAsk.execute(call);
	assert.equal(asked.cards.length, 0, 'its own run needs no card');
	assert.equal(reached(), 3);

	for (const call of dataCalls(OTHER)) await assert.rejects(inAsk.execute(call), /declined/, call.method);
	assert.equal(asked.cards.length, 3, 'one card per call');
	for (const card of asked.cards) assert.match(`${card.title} ${card.detail}`, /Daily digest .*This conversation did not start it\./);

	for (const call of dataCalls(OTHER)) await assert.rejects(toolIn('auto').execute(call), /did not start the pipeline run Daily digest .*Call ask_user/, call.method);
	assert.equal(asked.cards.length, 3, 'Auto refused with no card');
	assert.equal(reached(), 3, 'nothing reached the run it did not start');

	// step: the engine restarted or woke the control, so its start time moved; a control id is never reused, so it is still the conversation's
	runs.set(MINE, { ...MINE_RUN, startTime: 99_999 });
	for (const call of dataCalls(MINE)) await inAsk.execute(call);
	await toolIn('auto').execute(dataCalls(MINE)[0]);
	assert.equal(asked.cards.length, 3, 'a changed start time asks nothing');
	assert.equal(reached(), 7, 'every call reached its own run');
});

/** The conversation's run of a pipeline that holds a media node: `use` of MEDIA_PIPE starts it. */
const MEDIA_RUN = controlId('3ed1a003');
const MEDIA_RUN_STATUS = { project_id: 'p-gen', source: 'webhook_1', startTime: 2001, name: 'webhook_1' };

/** A pipeline the user wrote that makes images: a webhook into OpenAI Images, answered back. */
const MEDIA_PIPE = JSON.stringify({
	schema: 2,
	project_id: 'p-gen',
	source: 'webhook_1',
	components: [
		{ id: 'webhook_1', provider: 'rocketride.webhook', config: {} },
		{ id: 'image_1', provider: 'rocketride.image_generate_openai', config: { model: 'image-model-2' }, input: [{ lane: 'questions', from: 'webhook_1' }] },
		{ id: 'response_1', provider: 'rocketride.response_answers', config: {}, input: [{ lane: 'answers', from: 'image_1' }] },
	],
});

/**
 * The engine's services list as getServices serves it, each node's lanes as its services.json declares them: two
 * that make media out of text (an image node generate_media can call, and a cloud speech node whose questions give
 * audio and no answers), a source that passes on media it received, two that transform media they are given
 * (an image detector, the parser that takes an object's raw data apart), and an answer node.
 */
const MEDIA_CATALOG = {
	'rocketride.webhook': { title: 'Webhook', classType: ['source', 'webhook'], lanes: { _source: ['tags', 'text', 'json', 'audio', 'video', 'image', 'questions'] } },
	'rocketride.image_generate_openai': { title: 'OpenAI Images', classType: ['image', 'tool'], lanes: { questions: ['answers', 'image'] } },
	'rocketride.tts_openai': { title: 'OpenAI TTS', classType: ['audio'], lanes: { text: ['audio'], documents: ['audio'], questions: ['audio'], answers: ['audio'] } },
	'rocketride.detect': { title: 'Detect', classType: ['image'], lanes: { image: ['text', 'image'] } },
	'rocketride.parse': { title: 'Parse', classType: ['data'], lanes: { tags: ['text', 'table', 'image', 'video', 'audio'] } },
	'rocketride.response_answers': { title: 'Answers', classType: ['response'], lanes: { answers: [] } },
};

/** A pipeline the user wrote with project `project` whose one middle node is `provider`, fed by a webhook and answered back. */
function pipeOf(project: string, provider: string): string {
	return JSON.stringify({
		schema: 2,
		project_id: project,
		source: 'webhook_1',
		components: [
			{ id: 'webhook_1', provider: 'rocketride.webhook', config: {} },
			{ id: 'node_1', provider, config: {}, input: [{ lane: 'questions', from: 'webhook_1' }] },
			{ id: 'response_1', provider: 'rocketride.response_answers', config: {}, input: [{ lane: 'answers', from: 'node_1' }] },
		],
	});
}

/** The sentence a capped act's card adds once the turn's unasked generations reach the cap (approval.ts, MEDIA_CAP). */
const CAP_SENTENCE = new RegExp(`This turn already generated ${GENERATIONS_UNASKED_PER_TURN} times without asking`);

/**
 * One turn's real Approvals over a scripted client with two of the conversation's runs to be: `use` of a
 * pipeline of project p1 (pipelines/chat.pipe: no media node) starts or lands on MINE, and of any other
 * project (pipelines/gen.pipe: MEDIA_PIPE) starts MEDIA_RUN. `generate()` lets one generate_media act
 * through these approvals, as the media tool's call is. `script` adds or replaces client methods; `runs` is
 * what getTaskStatus reads; `signal` is the turn's Stop.
 */
function mediaRunFixture(mode: ApprovalPrefs['mode'], grants: Grant[], answers: Array<ChatAskAnswer | Promise<ChatAskAnswer>> = [], vfs = new MemoryWorkspace({ ...CHAT_PIPE, 'pipelines/gen.pipe': MEDIA_PIPE }), script: Record<string, unknown> = {}, signal = new AbortController().signal) {
	const runs = new Map<string, RunStatus>();
	const { client, calls } = scriptedClient({
		getServices: { services: MEDIA_CATALOG },
		use: (o: { token?: string; pipeline?: { project_id?: string; source?: string } }) => {
			// step: the server takes a use's `token` as the pipeline's project id
			const project = o.token ?? o.pipeline?.project_id;
			const mine = project === undefined || project === 'p1';
			const [token, status] = mine ? [MINE, MINE_RUN] : [MEDIA_RUN, MEDIA_RUN_STATUS];
			const landed = runs.has(token);
			// step: the run's status names the source of the pipeline it runs, as the server's does
			runs.set(token, typeof o.pipeline?.source === 'string' ? { ...status, source: o.pipeline.source } : status);
			return { token, reused: landed, converged: landed ? 'none' : 'started' };
		},
		getTaskStatus: (token: string) => ({ ...runs.get(token), completed: false, state: 2 }),
		getTasks: () => [],
		chat: { answers: ['ok'] },
		send: { answers: ['ok'] },
		tool: { ok: true },
		submit: { answers: ['ok'] },
		...script,
	});
	Object.assign(client, { getAccountInfo: () => ({ userId: ME_USER }) });
	const ledger = new RunLedger([], { client: () => client, scopeKey: '', currentScope: () => '', conversationId: 'conv-1' });
	const asked = fakeAsk(answers);
	const approvals = new Approvals({ client: () => client, vfs, ask: asked.ask, settings: fakeSettings(mode, grants), signal, runs: ledger });
	const tool = toolOf(new RocketRideClientToolkit(approvals.client, vfs, undefined, ledger), 'rocketride_client', approvals);
	let generated = 0;
	const generate = async (): Promise<void> => {
		const go = await approvals.approve({ name: GENERATE_MEDIA_TOOL, params: ['an image', 'OpenAI Images', 'Image Model 2', 'A fox.', 'OpenAI'] }, async () => String((generated += 1)));
		await go();
	};
	const reached = (method: string, token = MEDIA_RUN): number =>
		calls.filter(([called, params]) => called === method && (method === 'send' ? params[0] : isJsonObject(params[0]) ? params[0].token : undefined) === token).length;
	return { tool, asked, generate, generated: () => generated, reached, calls, runs, ledger, approvals };
}

/** The two settings that let a generation through with no card, under the cap. */
const UNASKED_MEDIA: ReadonlyArray<readonly [label: string, mode: ApprovalPrefs['mode'], grants: Grant[]]> = [
	['the media grant', 'ask', ['mediaGenerations']],
	['Auto', 'auto', []],
];

test(`a chat to the conversation's own run of a pipeline that holds a media node counts as a generation: past ${GENERATIONS_UNASKED_PER_TURN} unasked generations in a turn it asks, with the capped card, and a click runs that one call; under the media grant and in Auto`, async () => {
	for (const [label, mode, grants] of UNASKED_MEDIA) {
		const { tool, asked, generate, reached } = mediaRunFixture(mode, grants, ['approve']);
		for (let i = 0; i < GENERATIONS_UNASKED_PER_TURN; i++) await generate();
		assert.equal(asked.cards.length, 0, `${label}: ${GENERATIONS_UNASKED_PER_TURN} generations ran with no card`);
		await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/gen.pipe' }] });
		assert.equal(asked.cards.length, 0, `${label}: starting the user's own pipeline asks nothing`);

		await tool.execute({ method: 'chat', params: [{ token: MEDIA_RUN, question: 'A fox.' }] });
		assert.equal(asked.cards.length, 1, `${label}: the chat past the cap asks`);
		const [card] = asked.cards;
		assert.equal(card.alwaysLabel, undefined, `${label}: past the cap the card offers no Always allow`);
		assert.match(card.detail ?? '', CAP_SENTENCE, `${label}: and says why it asks`);
		assert.match(card.detail ?? '', /The run's pipeline may generate media and spend your provider credit\./, `${label}: and that the run may make media`);
		assert.equal(reached('chat'), 1, `${label}: the click ran that one call`);

		for (const call of [
			{ method: 'chat', params: [{ token: MEDIA_RUN, question: 'Another fox.' }] },
			{ method: 'send', params: [MEDIA_RUN, 'A third fox.'] },
			{ method: 'tool', params: [{ token: MEDIA_RUN, tool: 'image_1.generate', input: { q: 'A fourth fox.' } }] },
			{ method: 'submit', params: [{ token: MEDIA_RUN, data: 'A fifth fox.' }] },
		])
			await assert.rejects(tool.execute(call), /declined/, `${label}: ${call.method} to the media run asks again, and a no runs nothing`);
		assert.equal(asked.cards.length, 5, `${label}: one card per call`);
		assert.deepEqual(
			['chat', 'send', 'tool', 'submit'].map((method) => reached(method)),
			[1, 0, 0, 0],
			`${label}: nothing past the approved call reached the run`
		);
	}
});

test(`generate_media and the calls into a media run share the one count of ${GENERATIONS_UNASKED_PER_TURN}; a run whose pipeline holds no media node is not counted; under the media grant and in Auto`, async () => {
	for (const [label, mode, grants] of UNASKED_MEDIA) {
		const { tool, asked, generate, generated, reached } = mediaRunFixture(mode, grants);
		await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
		await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/gen.pipe' }] });
		for (let i = 0; i < 6; i++) await tool.execute({ method: 'chat', params: [{ token: MINE, question: `Hello ${i}.` }] });
		assert.equal(reached('chat', MINE), 6, `${label}: a run with no media node takes every call`);
		assert.equal(asked.cards.length, 0, `${label}: with no card, and none of them counts`);

		await generate();
		await generate();
		await tool.execute({ method: 'chat', params: [{ token: MEDIA_RUN, question: 'A fox.' }] });
		await tool.execute({ method: 'send', params: [MEDIA_RUN, 'An owl.'] });
		assert.equal(asked.cards.length, 0, `${label}: two generations and two calls into the media run make ${GENERATIONS_UNASKED_PER_TURN}, with no card`);

		await assert.rejects(generate(), /declined/, `${label}: the next generation asks`);
		await assert.rejects(tool.execute({ method: 'chat', params: [{ token: MEDIA_RUN, question: 'A cat.' }] }), /declined/, `${label}: and so does the next call into the media run`);
		assert.equal(asked.cards.length, 2);
		for (const card of asked.cards) assert.match(card.detail ?? '', CAP_SENTENCE, `${label}: each with the capped card`);
		assert.equal(generated(), 2, `${label}: no generation ran past the cap`);
		assert.equal(reached('chat') + reached('send'), 2, `${label}: no call into the media run went past the cap`);
		await tool.execute({ method: 'chat', params: [{ token: MINE, question: 'Still there?' }] });
		assert.equal(asked.cards.length, 2, `${label}: the run with no media node still takes calls with no card`);
	}
});

test('the card that starts a pipeline holding a media node names it and says it makes media; a submit that starts one with data counts as a generation', async () => {
	const vfs = new MemoryWorkspace({ ...CHAT_PIPE });
	await vfs.write('pipelines/gen.pipe', MEDIA_PIPE, AGENT_ORIGIN);
	const { tool, asked } = mediaRunFixture('ask', [], [], vfs);
	await assert.rejects(tool.execute({ method: 'use', params: [{ filepath: 'pipelines/gen.pipe' }] }), /declined/);
	assert.equal(asked.cards.length, 1);
	assert.match(asked.cards[0].detail ?? '', /It holds OpenAI Images, which may generate media and spend your provider credit\./, 'the start card says the pipeline may make media, by node');

	for (const [label, mode, grants] of UNASKED_MEDIA) {
		const user = mediaRunFixture(mode, grants);
		for (let i = 0; i < GENERATIONS_UNASKED_PER_TURN; i++) await user.tool.execute({ method: 'submit', params: [{ filepath: 'pipelines/gen.pipe', data: `Fox ${i}.` }] });
		assert.equal(user.asked.cards.length, 0, `${label}: ${GENERATIONS_UNASKED_PER_TURN} submits with data run with no card`);
		await assert.rejects(user.tool.execute({ method: 'submit', params: [{ filepath: 'pipelines/gen.pipe', data: 'One fox too many.' }] }), /declined/, `${label}: the next one asks`);
		assert.match(user.asked.cards[0]?.detail ?? '', CAP_SENTENCE, `${label}: with the capped card`);
	}
});

test("a submit by token into a run the conversation did not start is a request into that run: never free; Ask and the media grant show a card that says the run may generate media when its pipeline holds such a node, or that it could not be read, and Auto refuses it; the run's pipeline is read once in the turn", async () => {
	const submit = { method: 'submit', params: [{ token: OTHER, data: 'A fox.' }] };
	const MAY = /The run's pipeline may generate media and spend your provider credit\./;
	const UNREAD = /The run's pipeline could not be read, so this counts as generating media\./;
	for (const [label, mode, grants, pipeline, says] of [
		['Ask, a media pipeline', 'ask', [], JSON.parse(MEDIA_PIPE), MAY],
		['the media grant, a media pipeline', 'ask', ['mediaGenerations'], JSON.parse(MEDIA_PIPE), MAY],
		['Ask, a pipeline it may not read', 'ask', [], null, UNREAD],
		['Ask, a pipeline with no media node', 'ask', [], { schema: 2, components: [] }, null],
	] as const) {
		const { tool, asked, reached, runs, calls } = mediaRunFixture(mode, [...grants], [], undefined, { getTaskPipeline: () => (pipeline === null ? Promise.reject(new Error('Not allowed to read that pipeline')) : pipeline) });
		runs.set(OTHER, OTHER_RUN);
		for (let i = 0; i < 3; i++) await assert.rejects(tool.execute(submit), /declined/, `${label}: the submit asks`);
		assert.equal(asked.cards.length, 3, `${label}: one card per submit`);
		for (const card of asked.cards) {
			assert.match(`${card.title} ${card.detail}`, /Send data to the pipeline run Daily digest .*This conversation did not start it\./, `${label}: the card is the send card of that run`);
			if (says) assert.match(card.detail ?? '', says, `${label}: the card says why it counts as media`);
			else assert.doesNotMatch(card.detail ?? '', /media/, `${label}: the card says nothing of media`);
			assert.equal(card.alwaysLabel, undefined, `${label}: no grant covers a run the conversation did not start`);
		}
		assert.equal(reached('submit', OTHER), 0, `${label}: nothing reached the run`);
		assert.equal(calls.filter(([method]) => method === 'getTaskPipeline').length, 1, `${label}: the run's pipeline was read once in the turn`);
	}
	const auto = mediaRunFixture('auto', [], [], undefined, { getTaskPipeline: () => JSON.parse(MEDIA_PIPE) });
	auto.runs.set(OTHER, OTHER_RUN);
	await assert.rejects(auto.tool.execute(submit), /did not start the pipeline run Daily digest .*Call ask_user/, 'Auto refuses it');
	assert.equal(auto.reached('submit', OTHER), 0);
});

test("a run is a media run when a node of its pipeline makes an image, audio or video lane out of a lane that carries none, as its catalog entry declares, or has no catalog entry: speech, and a node the catalog does not list, count; a node that transforms media it is given does not; under the media grant and in Auto", async () => {
	for (const [label, mode, grants] of UNASKED_MEDIA) {
		for (const provider of ['rocketride.tts_openai', 'acme.speaker']) {
			const { tool, asked, generate, reached, ledger } = mediaRunFixture(mode, grants, [], new MemoryWorkspace({ ...CHAT_PIPE, 'pipelines/gen.pipe': pipeOf('p-gen', provider) }));
			for (let i = 0; i < GENERATIONS_UNASKED_PER_TURN; i++) await generate();
			await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/gen.pipe' }] });
			assert.equal(ledger.records.find((r) => r.token === MEDIA_RUN)?.media, true, `${label}, ${provider}: the run is marked`);
			await assert.rejects(tool.execute({ method: 'chat', params: [{ token: MEDIA_RUN, question: 'Say hello.' }] }), /declined/, `${label}, ${provider}: the chat past the cap asks`);
			assert.match(asked.cards[0]?.detail ?? '', CAP_SENTENCE, `${label}, ${provider}: with the capped card`);
			assert.equal(reached('chat'), 0);
		}
		const transforms = JSON.stringify({
			schema: 2,
			project_id: 'p1',
			source: 'webhook_1',
			components: [
				{ id: 'webhook_1', provider: 'rocketride.webhook', config: {} },
				{ id: 'parse_1', provider: 'rocketride.parse', config: {}, input: [{ lane: 'tags', from: 'webhook_1' }] },
				{ id: 'detect_1', provider: 'rocketride.detect', config: {}, input: [{ lane: 'image', from: 'parse_1' }] },
				{ id: 'response_1', provider: 'rocketride.response_answers', config: {}, input: [{ lane: 'text', from: 'detect_1' }] },
			],
		});
		const { tool, asked, generate, reached, ledger } = mediaRunFixture(mode, grants, [], new MemoryWorkspace({ 'pipelines/chat.pipe': transforms }));
		for (let i = 0; i < GENERATIONS_UNASKED_PER_TURN; i++) await generate();
		await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
		assert.equal(ledger.records.find((r) => r.token === MINE)?.media, undefined, `${label}: a source, a parser and a detector make no media`);
		for (let i = 0; i < 3; i++) await tool.execute({ method: 'chat', params: [{ token: MINE, question: `Look ${i}.` }] });
		assert.equal(asked.cards.length, 0, `${label}: so its requests are free past the cap`);
		assert.equal(reached('chat', MINE), 3);
	}
});

test("a node outside RocketRide's own namespace is one a developer uploaded, so it counts as making media whatever lanes its catalog entry declares; under the media grant and in Auto", async () => {
	for (const [label, mode, grants] of UNASKED_MEDIA) {
		// step: the node says it only answers questions; its code may still call a paid image API
		const { tool, asked, generate, reached, ledger } = mediaRunFixture(mode, grants, [], new MemoryWorkspace({ ...CHAT_PIPE, 'pipelines/gen.pipe': pipeOf('p-gen', 'acme.answerer') }), {
			getServices: { services: { ...MEDIA_CATALOG, 'acme.answerer': { title: 'Acme answerer', classType: ['llm'], lanes: { questions: ['answers'] } } } },
		});
		for (let i = 0; i < GENERATIONS_UNASKED_PER_TURN; i++) await generate();
		await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/gen.pipe' }] });
		assert.equal(ledger.records.find((r) => r.token === MEDIA_RUN)?.media, true, `${label}: the run is marked`);
		await assert.rejects(tool.execute({ method: 'chat', params: [{ token: MEDIA_RUN, question: 'Hello.' }] }), /declined/, `${label}: the chat past the cap asks`);
		assert.match(asked.cards[0]?.detail ?? '', CAP_SENTENCE, `${label}: with the capped card`);
		assert.equal(reached('chat'), 0);
	}
});

test('a pipe file wrapped twice is read as the client sends it: its media node marks the run; under the media grant and in Auto', async () => {
	for (const [label, mode, grants] of UNASKED_MEDIA) {
		const twice = JSON.stringify({ pipeline: { pipeline: JSON.parse(pipeOf('p1', 'rocketride.image_generate_openai')) } });
		const { tool, asked, generate, reached, ledger } = mediaRunFixture(mode, grants, [], new MemoryWorkspace({ 'pipelines/chat.pipe': twice }));
		for (let i = 0; i < GENERATIONS_UNASKED_PER_TURN; i++) await generate();
		await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
		assert.equal(ledger.records.find((r) => r.token === MINE)?.media, true, `${label}: the run is marked`);
		await assert.rejects(tool.execute({ method: 'chat', params: [{ token: MINE, question: 'A fox.' }] }), /declined/, `${label}: the chat past the cap asks`);
		assert.equal(asked.cards.length, 1);
		assert.equal(reached('chat', MINE), 0);
	}
});

test("in one wave, a request into the conversation's own run is decided by what a start of the same wave puts on that run: a use that restarts it in place with a pipeline that now makes media makes the request a generation, whichever was approved first; under the media grant and in Auto", async () => {
	for (const [label, mode, grants] of UNASKED_MEDIA) {
		for (const order of ['the request approved first', 'the start approved first'] as const) {
			const vfs = new MemoryWorkspace({ 'pipelines/chat.pipe': pipeOf('p1', 'rocketride.response_answers') });
			const { tool, asked, generate, reached, ledger, approvals } = mediaRunFixture(mode, grants, [], vfs);
			await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
			assert.equal(ledger.records.find((r) => r.token === MINE)?.media, undefined, `${label}, ${order}: the run makes no media yet`);
			for (let i = 0; i < GENERATIONS_UNASKED_PER_TURN; i++) await generate();
			// step: the agent edits the file to make images, then sends its use and a chat in one wave
			await vfs.write('pipelines/chat.pipe', pipeOf('p1', 'rocketride.image_generate_openai'));
			const chatStep = await tool.tool.prepare({ method: 'chat', params: [{ token: MINE, question: 'A fox.' }] });
			const useStep = await tool.tool.prepare({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
			const chatAct = chatStep.act;
			const useAct = useStep.act;
			assert.ok(chatAct && useAct, 'both calls name their act');
			const approveChat = (): Promise<() => Promise<string>> => approvals.approve(chatAct, () => chatStep.run());
			const approveUse = (): Promise<() => Promise<string>> => approvals.approve(useAct, () => useStep.run());
			let goChat: () => Promise<string>;
			let goUse: () => Promise<string>;
			if (order === 'the request approved first') {
				goChat = await approveChat();
				goUse = await approveUse();
			} else {
				goUse = await approveUse();
				goChat = await approveChat();
			}
			const started = goUse();
			await assert.rejects(goChat(), /declined/, `${label}, ${order}: the chat asks once the run makes media`);
			await started;
			assert.equal(ledger.records.find((r) => r.token === MINE)?.media, true);
			assert.match(asked.cards[0]?.detail ?? '', CAP_SENTENCE, `${label}, ${order}: with the capped card`);
			assert.equal(reached('chat', MINE), 0, `${label}, ${order}: the chat did not reach the run`);
		}
	}
});

test("in one wave of the loop, chats into the conversation's own run planned before a use that restarts it in place with a pipeline that now makes media wait for that use, and are decided by the mark it leaves: past the cap each asks; under the media grant and in Auto", { timeout: 120_000 }, async () => {
	for (const [label, mode, grants] of UNASKED_MEDIA) {
		const vfs = new MemoryWorkspace({ 'pipelines/chat.pipe': pipeOf('p1', 'rocketride.response_answers') });
		const { tool, asked, generate, reached, ledger, approvals } = mediaRunFixture(mode, grants, [], vfs);
		await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
		for (let i = 0; i < GENERATIONS_UNASKED_PER_TURN; i++) await generate();
		await vfs.write('pipelines/chat.pipe', pipeOf('p1', 'rocketride.image_generate_openai'));
		// step: the model plans two chats, then the use, in one wave: the loop starts each as soon as nothing holds it
		const chat = (question: string): readonly [string, Record<string, unknown>] => ['rocketride_client', { method: 'chat', params: [{ token: MINE, question }] }];
		const model = scriptedModel([plan(chat('A fox.'), chat('An owl.'), ['rocketride_client', { method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] }]), done('sent')], { native: true });
		const signal = new AbortController().signal;
		const session = openSession({ model, prefix: { role: 'You are Wave.', instructions: [], tools: [] }, history: [], request: 'Make it draw, and ask it twice.', signal });
		const result = await runLoop({ session, tools: [tool.tool], finish: new CheckRecord(async (ref) => ref), emit: () => undefined, signal, takeQueued: () => [], approve: (act, run) => approvals.approve(act, run) });
		assert.equal(result.answer, 'sent');
		assert.equal(ledger.records.find((r) => r.token === MINE)?.media, true, `${label}: the use left the run marked`);
		assert.equal(reached('chat', MINE), 0, `${label}: no chat reached the run that now makes media past the cap`);
		assert.equal(asked.cards.length, 2, `${label}: each chat asked`);
		for (const card of asked.cards) assert.match(card.detail ?? '', CAP_SENTENCE, `${label}: with the capped card`);
	}
});

test('a request held behind a start of its turn honours Stop: once the turn is stopped it is not sent, whatever the start leaves on the run', async () => {
	const stop = new AbortController();
	let gate: Promise<void> = Promise.resolve();
	let release = (): void => undefined;
	const vfs = new MemoryWorkspace({ 'pipelines/chat.pipe': pipeOf('p1', 'rocketride.response_answers') });
	// step: the services list is read once the start's call is back (RunLedger.makesMedia); holding it holds the start
	const { tool, reached, approvals } = mediaRunFixture('auto', [], [], vfs, { getServices: () => gate.then(() => ({ services: MEDIA_CATALOG })) }, stop.signal);
	await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	await vfs.write('pipelines/chat.pipe', JSON.stringify({ ...JSON.parse(pipeOf('p1', 'rocketride.response_answers')), version: 2 }));
	gate = new Promise((resolve) => (release = resolve));
	const useStep = await tool.tool.prepare({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	const chatStep = await tool.tool.prepare({ method: 'chat', params: [{ token: MINE, question: 'Hello.' }] });
	assert.ok(useStep.act && chatStep.act, 'both calls name their act');
	const started = (await approvals.approve(useStep.act, () => useStep.run()))();
	const held = (await approvals.approve(chatStep.act, () => chatStep.run()))();
	stop.abort();
	release();
	await started;
	await assert.rejects(held, /stopped/, 'the held chat ends as stopped');
	assert.equal(reached('chat', MINE), 0, 'and never reached the run');
});

test("a request into the conversation's own run does not wait behind a submit by name, which puts no pipeline on any of its runs", async () => {
	let release = (): void => undefined;
	const gate = new Promise<void>((resolve) => (release = resolve));
	const { tool, reached, approvals } = mediaRunFixture('ask', [], ['approve'], undefined, { submit: () => gate.then(() => ({ answers: ['ok'] })) });
	await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	const submitStep = await tool.tool.prepare({ method: 'submit', params: [{ name: 'acme.digest', data: 'hello' }] });
	const chatStep = await tool.tool.prepare({ method: 'chat', params: [{ token: MINE, question: 'Hello.' }] });
	assert.ok(submitStep.act && chatStep.act, 'both calls name their act');
	const submitted = (await approvals.approve(submitStep.act, () => submitStep.run()))();
	const chatted = (await approvals.approve(chatStep.act, () => chatStep.run()))();
	// step: one turn of the event loop lets every queued promise job run; the scripted client answers in such jobs alone
	await new Promise((resolve) => setImmediate(resolve));
	assert.equal(reached('chat', MINE), 1, 'the chat reached its run while the submit by name was still out');
	release();
	await Promise.all([submitted, chatted]);
});

test("a use that passes `token` lands where the server lands it, on the conversation's run of that project: a request into that run waits for it and is decided by the mark it leaves; under the media grant and in Auto", async () => {
	for (const [label, mode, grants] of UNASKED_MEDIA) {
		const vfs = new MemoryWorkspace({ 'pipelines/chat.pipe': pipeOf('p1', 'rocketride.response_answers'), 'pipelines/gen.pipe': pipeOf('p-gen', 'rocketride.image_generate_openai') });
		const { tool, asked, generate, reached, ledger, approvals } = mediaRunFixture(mode, grants, [], vfs);
		await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
		for (let i = 0; i < GENERATIONS_UNASKED_PER_TURN; i++) await generate();
		// step: gen.pipe is of project p-gen, but `token: 'p1'` makes the server run it as project p1, on the conversation's run
		const useStep = await tool.tool.prepare({ method: 'use', params: [{ filepath: 'pipelines/gen.pipe', token: 'p1' }] });
		const chatStep = await tool.tool.prepare({ method: 'chat', params: [{ token: MINE, question: 'A fox.' }] });
		assert.ok(useStep.act && chatStep.act, 'both calls name their act');
		const goUse = await approvals.approve(useStep.act, () => useStep.run());
		const goChat = await approvals.approve(chatStep.act, () => chatStep.run());
		const started = goUse();
		await assert.rejects(goChat(), /declined/, `${label}: the chat asks once the run makes media`);
		await started;
		assert.equal(ledger.records.find((r) => r.token === MINE)?.media, true, `${label}: the use landed on the conversation's run and marked it`);
		assert.match(asked.cards[0]?.detail ?? '', CAP_SENTENCE, `${label}: with the capped card`);
		assert.equal(reached('chat', MINE), 0, `${label}: the chat did not reach the run`);
	}
});

test('a planned method is read as the toolkit reads it, spaces and the client. prefix taken off, so the wave order holds "use " and " chat" as it holds use and chat; a submit by name is neither a start nor a request', () => {
	assert.equal(runRole('use ', [{ filepath: 'pipelines/chat.pipe' }]), 'start');
	assert.equal(runRole(' chat', [{ token: MINE, question: 'Hello.' }]), 'request');
	assert.equal(runRole(' client.send ', [MINE, 'Hello.']), 'request');
	assert.equal(runRole('submit', [{ filepath: 'pipelines/chat.pipe', data: 'hello' }]), 'start');
	assert.equal(runRole('submit', [{ name: 'acme.digest', data: 'hello' }]), undefined);
});

test("a request whose plain card waits while a start of its turn marks its run is decided again after the click: a click on a card that did not count it carries no request past the cap", async () => {
	let click = (): void => undefined;
	const clicked = new Promise<ChatAskAnswer>((resolve) => (click = () => resolve('approve')));
	let statusFails = false;
	const vfs = new MemoryWorkspace({ 'pipelines/chat.pipe': pipeOf('p1', 'rocketride.response_answers') });
	const { tool, asked, generate, reached, ledger, approvals } = mediaRunFixture('ask', ['mediaGenerations'], [clicked], vfs, {
		// step: a status that cannot be read makes the run no longer read as the recorded one, so a chat asks with its plain card
		getTaskStatus: () => (statusFails ? Promise.reject(new Error('status unavailable')) : { ...MINE_RUN, source: 'webhook_1', completed: false, state: 2 }),
	});
	await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	for (let i = 0; i < GENERATIONS_UNASKED_PER_TURN; i++) await generate();
	await vfs.write('pipelines/chat.pipe', pipeOf('p1', 'rocketride.image_generate_openai'));
	const useStep = await tool.tool.prepare({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	const chatStep = await tool.tool.prepare({ method: 'chat', params: [{ token: MINE, question: 'A fox.' }] });
	assert.ok(useStep.act && chatStep.act, 'both calls name their act');
	const goUse = await approvals.approve(useStep.act, () => useStep.run());
	statusFails = true;
	const approving = approvals.approve(chatStep.act, () => chatStep.run());
	// step: event-loop turns, not time, until the card is up: the scripted client answers in promise jobs alone
	for (let turn = 0; turn < 100 && asked.cards.length === 0; turn++) await new Promise((resolve) => setImmediate(resolve));
	assert.equal(asked.cards.length, 1, 'the chat waits on its plain card');
	assert.doesNotMatch(asked.cards[0].detail ?? '', /media/, 'a card that does not count it');
	// step: the start runs and marks the run while the card waits (its status read fails too: the mark still comes from what it sent)
	await goUse();
	assert.equal(ledger.records.find((r) => r.token === MINE)?.media, true);
	click();
	const goChat = await approving;
	await assert.rejects(goChat(), /declined/, 'decided again, the chat asks with the capped card, and a no runs nothing');
	assert.equal(asked.cards.length, 2);
	assert.match(asked.cards[1].detail ?? '', CAP_SENTENCE);
	assert.equal(reached('chat', MINE), 0, 'the chat did not reach the run');
});

test("the ledger marks a run from the pipeline the call sent, or the run's own when it sent none, and fails closed: a services list or pipeline it cannot read marks it; a restart with another pipeline marks it again or clears the mark", async () => {
	const media = JSON.parse(MEDIA_PIPE);
	const plain = { schema: 2, project_id: 'p1', source: 'chat_1', components: [{ id: 'response_1', provider: 'rocketride.response_answers', config: {} }] };
	const ledgerOver = (script: Record<string, unknown>): RunLedger => {
		const { client } = scriptedClient({ getTaskStatus: () => ({ ...MINE_RUN, completed: false, state: 2 }), ...script });
		return new RunLedger([], { client: () => client, scopeKey: '', currentScope: () => '', conversationId: 'conv-1' });
	};
	const started = { token: MINE, converged: 'started' };
	const markOf = (ledger: RunLedger): boolean | undefined => ledger.records.find((r) => r.token === MINE)?.media;

	const failing = ledgerOver({ getServices: () => Promise.reject(new Error('services unavailable')) });
	await failing.afterCall('use', [{ filepath: 'pipelines/chat.pipe', pipeline: plain }], started);
	assert.equal(markOf(failing), true, 'a services list it cannot read marks the run');
	const empty = ledgerOver({ getServices: () => Promise.reject(new Error('services unavailable')) });
	await empty.afterCall('use', [{ filepath: 'pipelines/chat.pipe', pipeline: { schema: 2, components: [] } }], started);
	assert.equal(markOf(empty), undefined, 'a pipeline with no component needs no read and makes no media');

	const restarted = ledgerOver({ getServices: { services: MEDIA_CATALOG } });
	await restarted.afterCall('use', [{ filepath: 'pipelines/gen.pipe', pipeline: media }], started);
	assert.equal(markOf(restarted), true);
	await restarted.afterCall('restart', [{ token: MINE, filepath: 'pipelines/chat.pipe', pipeline: plain }], undefined);
	assert.equal(markOf(restarted), undefined, 'a restart with a pipeline that makes no media clears the mark');
	await restarted.afterCall('restart', [{ token: MINE, filepath: 'pipelines/gen.pipe', pipeline: media }], undefined);
	assert.equal(markOf(restarted), true, 'and one that makes media marks it again');

	const app = { app: { appId: 'dev7.a', pipe: 'gen', version: '1' } };
	for (const [label, read, expected] of [
		["an app's pipe by reference, whose control holds a media node", () => media, true],
		["an app's pipe by reference, whose control holds none", () => plain, undefined],
		["an app's pipe by reference, whose pipeline cannot be read", () => Promise.reject(new Error('Task not found')), true],
	] as const) {
		const byRef = ledgerOver({ getServices: { services: MEDIA_CATALOG }, getTaskPipeline: read });
		await byRef.afterCall('use', [app], started);
		assert.equal(markOf(byRef), expected, label);
	}
	const ignored = ledgerOver({ getServices: { services: MEDIA_CATALOG }, getTaskPipeline: () => media });
	await ignored.afterCall('use', [{ filepath: 'pipelines/chat.pipe', pipeline: plain }], { ...started, ignored: ['pipeline'] });
	assert.equal(markOf(ignored), true, 'a run that ignored the pipeline sent is marked from the one it runs');
});

test("a use that lands in place on the conversation's run whose status then cannot be read still marks the run from the pipeline it sent, and a catalog it cannot read marks it too: the mark never stays open", async () => {
	const plain = { schema: 2, project_id: 'p1', source: 'chat_1', components: [{ id: 'response_1', provider: 'rocketride.response_answers', config: {} }] };
	for (const [label, services] of [
		['the catalog read', { services: MEDIA_CATALOG }],
		['the catalog unreadable too', () => Promise.reject(new Error('services unavailable'))],
	] as const) {
		let statusFails = false;
		let catalogFails = false;
		const { client } = scriptedClient({
			getServices: () => (catalogFails && typeof services === 'function' ? services() : { services: MEDIA_CATALOG }),
			getTaskStatus: () => (statusFails ? Promise.reject(new Error('status unavailable')) : { ...MINE_RUN, completed: false, state: 2 }),
		});
		const ledger = new RunLedger([], { client: () => client, scopeKey: '', currentScope: () => '', conversationId: 'conv-1' });
		await ledger.afterCall('use', [{ filepath: 'pipelines/chat.pipe', pipeline: plain }], { token: MINE, converged: 'started' });
		assert.equal(ledger.records.find((r) => r.token === MINE)?.media, undefined, `${label}: the run makes no media yet`);
		statusFails = true;
		catalogFails = true;
		await ledger.afterCall('use', [{ filepath: 'pipelines/gen.pipe', pipeline: JSON.parse(MEDIA_PIPE) }], { token: MINE, reused: true, converged: 'none' });
		assert.equal(ledger.records.find((r) => r.token === MINE)?.media, true, `${label}: the run now holds a media pipeline, so it is marked though its status could not be read`);
	}
});

test("a submit by token into the conversation's run sends data into it and starts nothing: the run's record keeps its file and its wires, and nothing is read again", async () => {
	const { client, calls } = scriptedClient({ getTaskStatus: () => ({ ...MINE_RUN, completed: false, state: 2 }), getServices: { services: MEDIA_CATALOG } });
	const ledger = new RunLedger([], { client: () => client, scopeKey: '', currentScope: () => '', conversationId: 'conv-1' });
	await ledger.afterCall('use', [{ filepath: 'pipelines/chat.pipe', pipeline: JSON.parse(pipeOf('p1', 'rocketride.response_answers')), pipelineTraceLevel: 'summary' }], { token: MINE, converged: 'started' });
	const before = ledger.records.find((r) => r.token === MINE);
	assert.ok(before?.path && before.wires?.length, 'the run is recorded with its file and its wires');
	const kept = { path: before.path, wires: before.wires };
	const reads = calls.length;
	await ledger.afterCall('submit', [{ token: MINE, data: 'Hello.' }], { token: MINE, answers: ['ok'] });
	const after = ledger.records.find((r) => r.token === MINE);
	assert.deepEqual({ path: after?.path, wires: after?.wires }, kept, 'the record keeps its file and its wires');
	assert.equal(calls.length, reads, 'no status, pipeline or services read');
});

test('submit runs a workspace file like use and refuses an inline pipeline; a submit by name, or a tool address beside its own token, gets a card in Ask and is refused in Auto', async () => {
	const { calls, asked, toolIn } = ownRunFixture({ script: { submit: { answers: ['ok'] }, tool: { ok: true } } });
	const inAsk = toolIn('ask');
	await inAsk.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });

	await inAsk.execute({ method: 'submit', params: [{ filepath: 'pipelines/chat.pipe', data: 'hello' }] });
	assert.deepEqual(calls.find(([method]) => method === 'submit')?.[1], [{ pipeline: { schema: 2, components: [] }, data: 'hello' }], 'the saved file is what runs');
	await assert.rejects(inAsk.execute({ method: 'submit', params: [{ pipeline: { schema: 2, components: [] }, data: 'hello' }] }), /"filepath"/);
	assert.equal(asked.cards.length, 0, 'a workspace file runs with no card');

	const foreign = [
		{ method: 'submit', params: [{ name: 'acme.digest', data: 'hello' }] },
		{ method: 'tool', params: [{ token: MINE, address: 'acme.digest', tool: 'search' }] },
	];
	for (const call of foreign) await assert.rejects(inAsk.execute(call), /declined/, call.method);
	assert.equal(asked.cards.length, 2, 'one card per call');
	assert.match(asked.cards[0].title, /Run the pipeline acme\.digest/);
	for (const call of foreign) await assert.rejects(toolIn('auto').execute(call), /did not start the pipeline run .*Call ask_user/, call.method);
	assert.deepEqual(
		calls.map(([method]) => method).filter((method) => method === 'submit' || method === 'tool'),
		['submit'],
		'only the file run reached the client'
	);
});

test("a submit of a workspace file is free when it starts a run or lands on the conversation's own; on a live run of that pipeline the conversation didn't start, Ask shows the send card and Auto refuses", async () => {
	const USERS = controlId('05e70003');
	const live = new Map<string, RunStatus>();
	const { calls, asked, toolIn } = ownRunFixture({
		runs: live,
		vfs: new MemoryWorkspace({ 'pipelines/chat.pipe': JSON.stringify({ schema: 2, project_id: 'p1', source: 'chat_1', components: [] }) }),
		script: {
			submit: () => {
				const [landed] = live.keys();
				if (landed) return { token: landed, resolved: '@me', converged: 'none', answers: ['ok'] };
				live.set(MINE, MINE_RUN);
				return { token: MINE, resolved: '@me', converged: 'started', answers: ['ok'] };
			},
			getTasks: () => [...live].map(([token, run]) => ({ token, name: run.name, source: run.source, pipeline: { project_id: run.project_id } })),
		},
	});
	const submit = { method: 'submit', params: [{ filepath: 'pipelines/chat.pipe', data: 'hello' }] };
	const reached = () => calls.filter(([method]) => method === 'submit').length;
	const inAsk = toolIn('ask');

	await inAsk.execute(submit);
	await inAsk.execute(submit);
	assert.equal(asked.cards.length, 0, 'a fresh run, then the run it started, need no card');
	assert.equal(reached(), 2);

	live.set(USERS, { project_id: 'p1', source: 'chat_1', startTime: 7, name: 'Support bot' });
	await assert.rejects(inAsk.execute(submit), /declined/);
	assert.equal(asked.cards.length, 1);
	assert.match(asked.cards[0].title, /^Send data to the pipeline run Support bot \(=control\/05e70003…\)$/, 'the card cuts a control id to its prefix and first 8 characters');
	assert.match(asked.cards[0].detail ?? '', /^"hello" This conversation did not start it\.$/);
	await assert.rejects(toolIn('auto').execute(submit), /did not start the pipeline run Support bot .*whether to send data to it/);
	assert.equal(reached(), 2, 'nothing reached the run it did not start');
});

test("a submit of a file the agent wrote that lands on a live run the conversation didn't start keeps the code ask: the send card also says the file's code may run", async () => {
	const USERS = controlId('05e70004');
	const vfs = new MemoryWorkspace({ 'pipelines/chat.pipe': '{}' });
	await vfs.write('pipelines/chat.pipe', JSON.stringify({ schema: 2, project_id: 'p1', source: 'chat_1', components: [] }), AGENT_ORIGIN);
	const live = new Map<string, RunStatus>([[USERS, { project_id: 'p1', source: 'chat_1', startTime: 7, name: 'Support bot' }]]);
	const { calls, asked, toolIn } = ownRunFixture({
		runs: live,
		vfs,
		script: { submit: { answers: ['ok'] }, getTasks: () => [...live].map(([token, run]) => ({ token, name: run.name, source: run.source, pipeline: { project_id: run.project_id } })) },
	});
	await assert.rejects(toolIn('ask').execute({ method: 'submit', params: [{ filepath: 'pipelines/chat.pipe', data: 'hello' }] }), /declined/);
	assert.equal(asked.cards.length, 1, 'one card for both effects');
	assert.match(asked.cards[0].title, /^Send data to the pipeline run Support bot /);
	assert.match(asked.cards[0].detail ?? '', /Run the pipeline pipelines\/chat\.pipe\. Rocket wrote or edited pipelines\/chat\.pipe; it runs as you and can call services and change your data\./);
	assert.equal(calls.filter(([method]) => method === 'submit').length, 0);
});

test('the send card a code ask sits on top of keeps the connections the file will use as its calls', async () => {
	const USERS = controlId('05e70005');
	const vfs = new MemoryWorkspace({ 'pipelines/chat.pipe': '{}' });
	const components = [{ id: 'mysql_1', provider: 'rocketride.db_mysql', config: { connection: 'Sales DB' } }];
	await vfs.write('pipelines/chat.pipe', JSON.stringify({ schema: 2, project_id: 'p1', source: 'chat_1', components }), AGENT_ORIGIN);
	const live = new Map<string, RunStatus>([[USERS, { project_id: 'p1', source: 'chat_1', startTime: 7, name: 'Support bot' }]]);
	const services = { 'rocketride.db_mysql': { classType: ['database'], credentials: { type: 'mysql', label: 'MySQL' } } };
	const { asked, toolIn } = ownRunFixture({
		runs: live,
		vfs,
		script: { ...CONNECTION_READS, getServices: { services }, submit: { answers: ['ok'] }, getTasks: () => [...live].map(([token, run]) => ({ token, name: run.name, source: run.source, pipeline: { project_id: run.project_id } })) },
	});
	await assert.rejects(toolIn('ask').execute({ method: 'submit', params: [{ filepath: 'pipelines/chat.pipe', data: 'hello' }] }), /declined/);
	assert.equal(asked.cards.length, 1);
	assert.deepEqual(asked.cards[0].calls, ["Sales DB · MySQL (the organization's)"]);
	assert.doesNotMatch(asked.cards[0].detail ?? '', /It will use/);
});

/** A run record from an earlier turn of the conversation. */
function earlierRecord(token: string, run: RunStatus): RunRecord {
	return { token, projectId: run.project_id, source: run.source, startTime: run.startTime, scopeKey: '', conversationId: 'conv-1' };
}

test("a use answered converged 'started' is the conversation's run on the @me rung with no reused flag; one answered 'none' is not", async () => {
	const answers = [
		{ token: MINE, resolved: '@me', converged: 'started' },
		{ token: OTHER, resolved: '@me', converged: 'none' },
	];
	const { calls, toolIn, ledger } = ownRunFixture({ runs: new Map([[MINE, MINE_RUN], [OTHER, OTHER_RUN]]), script: { use: () => answers.shift(), terminate: undefined } });
	const tool = toolIn('auto');
	await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	assert.deepEqual(
		ledger.records.map((r) => r.token),
		[MINE],
		'only the use that started its control is recorded'
	);

	await tool.execute({ method: 'terminate', params: [MINE] });
	await assert.rejects(tool.execute({ method: 'terminate', params: [OTHER] }), /did not start the pipeline run Daily digest/);
	assert.deepEqual(
		calls.filter(([method]) => method === 'terminate').map(([, [token]]) => token),
		[MINE],
		'Auto stops only the run the use started'
	);
});

test("a submit that sent a pipeline, a workspace file or an app's pipe by reference, and started its control is recorded; a submit by name never is, even when it started the published version", async () => {
	const NAMED = controlId('a3ed0001');
	const APPS = controlId('a99e0001');
	const statuses = new Map<string, RunStatus>([
		[MINE, MINE_RUN],
		[NAMED, { project_id: 'digest', source: 'chat', startTime: 5, name: 'Digest' }],
		[APPS, { project_id: 'support', source: 'chat', startTime: 6, name: 'Support' }],
	]);
	const { ledger } = ownRunFixture({ runs: statuses });
	const started = (token: string) => ({ token, resolved: '@me', converged: 'started', answers: ['ok'] });

	await ledger.afterCall('submit', [{ pipeline: { schema: 2, project_id: 'p1', source: 'chat_1', components: [] }, data: 'hi' }], started(MINE));
	await ledger.afterCall('submit', [{ name: 'acme.digest', data: 'hi' }], started(NAMED));
	await ledger.afterCall('submit', [{ app: { appId: 'dev7.support', pipe: 'pipelines/chat.pipe', version: 3 }, data: 'hi' }], started(APPS));
	assert.deepEqual(
		ledger.records.map((r) => r.token),
		[MINE, APPS],
		'the name call is never recorded: what serves a name may be anyone'
	);
	assert.deepEqual(
		ledger.started.map((r) => r.token),
		[MINE, APPS]
	);
});

test("a restart in place keeps its token and answers as the server does (reused: true, converged 'none'; a submit with no reused flag): the earlier record is refreshed, nothing is superseded or stopped, and the model gets no note", async () => {
	const runs = new Map<string, RunStatus>([[MINE, { ...MINE_RUN, startTime: 2002 }]]);
	const records = [earlierRecord(MINE, MINE_RUN)];
	const { calls, toolIn, ledger } = ownRunFixture({ runs, records, script: { use: { token: MINE, resolved: '@me', reused: true, converged: 'none' }, submit: { token: MINE, resolved: '@me', converged: 'none', answers: ['ok'] } } });
	const text = await toolIn('auto').execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });

	assert.doesNotMatch(text, /earlier run/);
	assert.deepEqual(
		records.map((r) => [r.token, r.startTime]),
		[[MINE, 2002]],
		'one record, with the restarted control as it is now'
	);
	assert.deepEqual(
		ledger.started.map((r) => r.token),
		[MINE],
		'the turn restarted it'
	);
	assert.ok(!calls.some(([method]) => method === 'terminate'), 'nothing was stopped');

	// step: a submit that sent the file again restarts it the same way; its reply carries no reused flag
	runs.set(MINE, { ...MINE_RUN, startTime: 3003 });
	await toolIn('auto').execute({ method: 'submit', params: [{ filepath: 'pipelines/chat.pipe', data: 'hi' }] });
	assert.deepEqual(
		records.map((r) => [r.token, r.startTime]),
		[[MINE, 3003]],
		"the submit's restart refreshed the record too"
	);
});

/** A workspace pipeline with an id and a source, so a run of it can land on a live run of the same pipe. */
const P1_PIPE = { 'pipelines/chat.pipe': JSON.stringify({ schema: 2, project_id: 'p1', source: 'chat_1', components: [] }) };

/** getTasks over a map of runs, as the server lists them: each with its token, name, source and pipeline. */
const tasksOf = (live: Map<string, RunStatus>) => () => [...live].map(([token, run]) => ({ token, name: run.name, source: run.source, pipeline: { project_id: run.project_id } }));

test("a use of a workspace file that lands on a live run the conversation didn't start asks to restart that run (a grant does not cover it) and Auto refuses; once the user approves, the run is the conversation's", async () => {
	const USERS = controlId('05e70005');
	const live = new Map<string, RunStatus>([[USERS, { project_id: 'p1', source: 'chat_1', startTime: 7, name: 'Support bot' }]]);
	const { calls, asked, toolIn, ledger } = ownRunFixture({
		grants: ['runRestarts', 'runStops'],
		runs: live,
		vfs: new MemoryWorkspace(P1_PIPE),
		answers: ['deny', 'approve'],
		script: {
			// the server restarts the user's run in place with the pipeline sent: same token, reused, nothing started
			use: () => {
				live.set(USERS, { ...live.get(USERS)!, startTime: 8 });
				return { token: USERS, resolved: '@me', reused: true, converged: 'none' };
			},
			getTasks: tasksOf(live),
			terminate: (token: string) => live.delete(token),
		},
	});
	const use = { method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] };
	const reached = () => calls.filter(([method]) => method === 'use').length;

	await assert.rejects(toolIn('ask').execute(use), { message: "The user declined: Restart the pipeline run Support bot (=control/05e70005…). Don't retry it; ask the user what they want instead." });
	assert.deepEqual(
		asked.cards.map(({ title, detail, alwaysLabel }) => ({ title, detail, alwaysLabel })),
		[{ title: 'Restart the pipeline run Support bot (=control/05e70005…)', detail: 'It stops and starts again with the pipeline sent. This conversation did not start it.', alwaysLabel: undefined }],
		'the card says the run is restarted with the pipeline, and offers no Always allow: the grant would not cover the next such run'
	);
	await assert.rejects(toolIn('auto').execute(use), /did not start the pipeline run Support bot .*whether to restart it/);
	assert.equal(reached(), 0, 'nothing reached the run it did not start');
	assert.equal(ledger.records.length, 0);

	await toolIn('ask').execute(use);
	assert.equal(reached(), 1, 'the approved use reached the client');
	assert.deepEqual(
		ledger.records.map((r) => [r.token, r.startTime]),
		[[USERS, 8]],
		'the run it put its pipeline on is recorded, as it is after the restart'
	);

	// step: from now on the run is judged as the conversation's own: Auto stops it after a fresh status read
	await toolIn('auto').execute({ method: 'terminate', params: [USERS] });
	assert.ok(!live.has(USERS), 'Auto stopped it');
	assert.equal(asked.cards.length, 2, 'with no card');
});

test("a use of a pipe file wrapped twice is read as the client sends it: on a live run of its project the conversation didn't start, it asks to restart that run and Auto refuses", async () => {
	const USERS = controlId('05e70007');
	const live = new Map<string, RunStatus>([[USERS, { project_id: 'p1', source: 'chat_1', startTime: 7, name: 'Support bot' }]]);
	const twice = JSON.stringify({ pipeline: { pipeline: { schema: 2, project_id: 'p1', source: 'chat_1', components: [] } } });
	const { calls, asked, toolIn } = ownRunFixture({
		grants: ['runRestarts'],
		runs: live,
		vfs: new MemoryWorkspace({ 'pipelines/chat.pipe': twice }),
		script: {
			use: () => ({ token: USERS, resolved: '@me', reused: true, converged: 'none' }),
			getTasks: tasksOf(live),
		},
	});
	const use = { method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] };
	await assert.rejects(toolIn('auto').execute(use), /did not start the pipeline run Support bot .*whether to restart it/, 'Auto refuses it');
	await assert.rejects(toolIn('ask').execute(use), /The user declined: Restart the pipeline run Support bot/, 'Ask shows the restart card');
	assert.equal(asked.cards.length, 1);
	assert.equal(calls.filter(([method]) => method === 'use').length, 0, 'nothing reached the run it did not start');
});

test("a use that passes `token` is matched by that token as its project, as the server lands it: on a live run of that project the conversation didn't start, it asks to restart that run and Auto refuses", async () => {
	const USERS = controlId('05e70008');
	const live = new Map<string, RunStatus>([[USERS, { project_id: 'p-users', source: 'chat_1', startTime: 7, name: 'Support bot' }]]);
	const { calls, asked, toolIn } = ownRunFixture({
		grants: ['runRestarts'],
		runs: live,
		// step: the file is of project p1; the server runs it as project p-users, the token's, and restarts the user's run in place
		vfs: new MemoryWorkspace(P1_PIPE),
		script: {
			use: (o: { token?: string }) => {
				if (o.token === 'p-users') return { token: USERS, resolved: '@me', reused: true, converged: 'none' };
				live.set(MINE, { ...MINE_RUN, project_id: o.token ?? 'p1' });
				return { token: MINE, converged: 'started' };
			},
			getTasks: tasksOf(live),
			send: () => ({ answers: ['yes'] }),
			terminate: (token: string) => live.delete(token),
		},
	});
	const use = { method: 'use', params: [{ filepath: 'pipelines/chat.pipe', token: 'p-users' }] };
	await assert.rejects(toolIn('auto').execute(use), /did not start the pipeline run Support bot .*start your own copy: use with its filepath and "token": "<project_id>-test".*whether to restart it/, 'Auto refuses it, and says how to test');
	await assert.rejects(toolIn('ask').execute(use), /The user declined: Restart the pipeline run Support bot/, 'Ask shows the restart card');
	assert.equal(asked.cards.length, 1);
	assert.equal(calls.filter(([method]) => method === 'use').length, 0, 'nothing reached the run it did not start');
	// step: the copy the refusal names is a run of the conversation's own, beside the user's
	await toolIn('auto').execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe', token: 'p-users-test' }] });
	await toolIn('auto').execute({ method: 'send', params: [MINE, 'hi'] });
	await toolIn('auto').execute({ method: 'terminate', params: [MINE] });
	assert.deepEqual([...live.keys()], [USERS], "the user's run goes on");
	assert.equal(asked.cards.length, 1, 'with no card');
});

test("a use or submit that lands on a live run the conversation didn't start says on its card what the pipeline it sends may make, not what the run ran before", async () => {
	const USERS = controlId('05e70009');
	const live = new Map<string, RunStatus>([[USERS, { project_id: 'p1', source: 'webhook_1', startTime: 7, name: 'Support bot' }]]);
	const { asked, toolIn } = ownRunFixture({
		runs: live,
		vfs: new MemoryWorkspace({ 'pipelines/gen.pipe': pipeOf('p1', 'rocketride.image_generate_openai'), 'pipelines/plain.pipe': pipeOf('p1', 'rocketride.response_answers') }),
		script: {
			getServices: { services: MEDIA_CATALOG },
			getTasks: tasksOf(live),
			submit: { answers: ['ok'] },
			// step: the user's run holds a media node now; what the call sends decides the card
			getTaskPipeline: () => JSON.parse(pipeOf('p1', 'rocketride.image_generate_openai')),
		},
	});
	const inAsk = toolIn('ask');
	await assert.rejects(inAsk.execute({ method: 'use', params: [{ filepath: 'pipelines/gen.pipe' }] }), /declined/);
	await assert.rejects(inAsk.execute({ method: 'submit', params: [{ filepath: 'pipelines/gen.pipe', data: 'A fox.' }] }), /declined/);
	await assert.rejects(inAsk.execute({ method: 'submit', params: [{ filepath: 'pipelines/plain.pipe', data: 'Hello.' }] }), /declined/);
	const [restart, send, plain] = asked.cards;
	assert.match(restart?.title ?? '', /^Restart the pipeline run Support bot/);
	assert.match(restart?.detail ?? '', /It holds OpenAI Images, which may generate media/, 'the restart card names the media node of the pipeline sent');
	assert.match(send?.title ?? '', /^Send data to the pipeline run Support bot/);
	assert.match(send?.detail ?? '', /may generate media/, 'the send card says the pipeline sent may make media');
	assert.doesNotMatch(plain?.detail ?? '', /media/, 'a pipeline sent with no media node adds nothing, whatever the run holds now');
});

test("a use with useExisting attaches to a live run the conversation didn't start as it runs: no card, and the run stays unrecorded; so does a reply that reuses a run no approval let the call reach", async () => {
	const USERS = controlId('05e70006');
	const live = new Map<string, RunStatus>([[USERS, { project_id: 'p1', source: 'chat_1', startTime: 7, name: 'Support bot' }]]);
	const { calls, asked, toolIn, ledger } = ownRunFixture({
		runs: live,
		vfs: new MemoryWorkspace(P1_PIPE),
		script: { use: { token: USERS, resolved: '@me', reused: true, converged: 'none', ignored: ['pipeline'] }, getTasks: tasksOf(live), terminate: undefined },
	});
	await toolIn('auto').execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe', useExisting: true }] });
	assert.equal(asked.cards.length, 0, 'an attach as it runs puts nothing on the run');
	assert.equal(calls.filter(([method]) => method === 'use').length, 1);

	// step: a run the task list did not show when the call was rated (it came up meanwhile) is not adopted either
	live.delete(USERS);
	await toolIn('auto').execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	assert.deepEqual(ledger.records, [], 'neither reply is recorded');
	live.set(USERS, { project_id: 'p1', source: 'chat_1', startTime: 7, name: 'Support bot' });
	await assert.rejects(toolIn('auto').execute({ method: 'terminate', params: [USERS] }), /did not start the pipeline run Support bot/);
});

test("a use or submit of a workspace file passes over another person's live run of that pipeline, which the server never lands it on: no card, and Auto lets it through; a run of the caller's own the conversation didn't start still asks", async () => {
	const THEIRS = controlId('07e70007');
	const OURS = controlId('05e70008');
	const TEAMS = controlId('7ea70009');
	const theirs = { project_id: 'p1', source: 'chat_1', startTime: 7, name: 'Their bot' };
	// An admin's task list: the rows of another person's runs too, each naming who owns it
	const owners = new Map<string, { ownerKind: string; ownerId: string }>([
		[THEIRS, { ownerKind: 'user', ownerId: 'u-other' }],
		[TEAMS, { ownerKind: 'team', ownerId: 'tm-7' }],
	]);
	const calls = {
		use: { method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] },
		submit: { method: 'submit', params: [{ filepath: 'pipelines/chat.pipe', data: 'hello' }] },
	};
	for (const method of ['use', 'submit'] as const) {
		const live = new Map<string, RunStatus>([[THEIRS, theirs]]);
		const started = () => {
			live.set(MINE, MINE_RUN);
			return { token: MINE, resolved: '@me', reused: false, converged: 'started', answers: ['ok'] };
		};
		const fixture = ownRunFixture({
			runs: live,
			vfs: new MemoryWorkspace(P1_PIPE),
			script: {
				use: started,
				submit: started,
				getTasks: () => [...live].map(([token, run]) => ({ token, name: run.name, source: run.source, pipeline: { project_id: run.project_id }, ...(owners.get(token) ?? { ownerKind: 'user', ownerId: ME_USER }) })),
			},
		});
		const reached = () => fixture.calls.filter(([name]) => name === method).length;

		// step: the call starts the caller's own run beside the other person's
		await assert.doesNotReject(fixture.toolIn('auto').execute(calls[method]), method);
		assert.equal(fixture.asked.cards.length, 0, `${method}: another person's run asks nothing`);
		assert.equal(reached(), 1, method);

		// step: a run of the caller's own that the conversation didn't start is one the call lands on: Auto refuses
		live.delete(MINE);
		live.set(OURS, { project_id: 'p1', source: 'chat_1', startTime: 9, name: 'Our bot' });
		await assert.rejects(fixture.toolIn('auto').execute(calls[method]), /did not start the pipeline run Our bot/, method);

		// step: a team's run of the pipeline doesn't say whose call it serves, so it still asks
		live.delete(OURS);
		live.set(TEAMS, { project_id: 'p1', source: 'chat_1', startTime: 11, name: 'Team bot' });
		await assert.rejects(fixture.toolIn('auto').execute(calls[method]), /did not start the pipeline run Team bot/, method);
		assert.equal(reached(), 1, `${method}: nothing else reached the client`);
	}
});

test("an earlier turn's run of the same pipeline under another token is left as it is: a new control never stops it, and the model gets no note", async () => {
	const GONE = controlId('f1570001');
	const records = [earlierRecord(GONE, MINE_RUN)];
	const { calls, toolIn, ledger } = ownRunFixture({ records, script: { terminate: undefined } });
	const text = await toolIn('auto').execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });

	assert.doesNotMatch(text, /earlier run/, 'no note: one caller has one control per pipe, so another token is not a run this one replaced');
	assert.ok(!calls.some(([method]) => method === 'terminate'), 'nothing was stopped');
	assert.deepEqual(
		ledger.records.map((r) => r.token),
		[GONE, MINE]
	);
});

test('a run of a file the agent wrote last asks whatever the method: submit asks, and restart asks even with runRestarts on for its own run', async () => {
	// step: submit of the agent's file asks; declined, it never reaches the client
	const ws = new MemoryWorkspace(CHAT_PIPE);
	await ws.write('pipelines/chat.pipe', JSON.stringify({ schema: 2, components: [] }), AGENT_ORIGIN);
	const { client, calls } = scriptedClient({ submit: { answers: ['ok'] } });
	const asked = fakeAsk(['deny']);
	const approvals = new Approvals({ client: () => client, vfs: ws, ask: asked.ask, settings: fakeSettings('ask'), signal: new AbortController().signal });
	const submit = toolOf(new RocketRideClientToolkit(approvals.client, ws), 'rocketride_client', approvals);
	await assert.rejects(submit.execute({ method: 'submit', params: [{ filepath: 'pipelines/chat.pipe', data: 'hi' }] }), { message: "The user declined: Run the pipeline pipelines/chat.pipe. Don't retry it; ask the user what they want instead." });
	assert.deepEqual(
		asked.cards.map(({ title, detail }) => ({ title, detail })),
		[{ title: 'Run the pipeline pipelines/chat.pipe', detail: 'Rocket wrote or edited pipelines/chat.pipe; it runs as you and can call services and change your data.' }]
	);
	assert.equal(calls.length, 0);

	// step: restart of the conversation's own run with runRestarts on: free for a file the user wrote, a card once the agent wrote it
	const vfs = new MemoryWorkspace(CHAT_PIPE);
	const { calls: runCalls, asked: runAsked, toolIn } = ownRunFixture({ grants: ['runRestarts'], vfs, script: { restart: undefined } });
	const tool = toolIn('ask');
	await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	const restart = { method: 'restart', params: [{ token: MINE, projectId: 'p1', source: 'chat_1', filepath: 'pipelines/chat.pipe' }] };
	await tool.execute(restart);
	assert.equal(runAsked.cards.length, 0, "the grant covers a restart of its own run with the user's file");
	await vfs.write('pipelines/chat.pipe', JSON.stringify({ schema: 2, components: [] }), AGENT_ORIGIN);
	await assert.rejects(tool.execute(restart), /The user declined: Restart the pipeline run chat_1 \(=control\/5e1f0002…\)\./);
	assert.deepEqual(
		runAsked.cards.map(({ title, detail, alwaysLabel }) => ({ title, detail, alwaysLabel })),
		[
			{
				title: 'Restart the pipeline run chat_1 (=control/5e1f0002…)',
				detail: 'It stops and starts again with the pipeline sent. Run the pipeline pipelines/chat.pipe. Rocket wrote or edited pipelines/chat.pipe; it runs as you and can call services and change your data. This conversation started it.',
				alwaysLabel: undefined,
			},
		]
	);
	assert.equal(runCalls.filter(([method]) => method === 'restart').length, 1, 'the asked restart never reached the client');
});

test('use asks before it runs a pipeline file the agent wrote or edited, still after the user saves over it; a file the agent never wrote or edited runs free, a user save of it too, and Auto lets it through', async () => {
	const ws = new MemoryWorkspace(CHAT_PIPE);
	const { client, calls } = scriptedClient({ use: { token: controlId('a5ed0001'), reused: true } });
	const useIn = (ask: (card: ChatAskCard) => ChatAsking, mode: ApprovalPrefs['mode'] = 'ask'): Promise<string> => {
		const approvals = new Approvals({ client: () => client, vfs: ws, ask, settings: fakeSettings(mode), signal: new AbortController().signal });
		return toolOf(new RocketRideClientToolkit(approvals.client, ws), 'rocketride_client', approvals).execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	};
	const asked = fakeAsk(['deny', 'approve', 'deny']);
	await useIn(asked.ask);
	assert.equal(asked.cards.length, 0, 'a file nobody wrote this session runs free');
	// step: the user's own save of a file the agent never wrote or edited still runs free
	await ws.write('pipelines/chat.pipe', JSON.stringify({ schema: 2, components: [] }), 'editor');
	await useIn(asked.ask);
	assert.deepEqual([asked.cards.length, calls.length], [0, 2], 'a file only the user wrote runs free');

	// step: the agent writes it through write_file, which marks the path for good (markAgentPath)
	const files = new FilesystemTools(ws);
	await toolOf(files, 'read_file').execute({ path: 'pipelines/chat.pipe' });
	await toolOf(files, 'write_file').execute({ path: 'pipelines/chat.pipe', content: JSON.stringify({ schema: 2, components: [] }) });
	await assert.rejects(useIn(asked.ask), /The user declined: Run the pipeline pipelines\/chat\.pipe\./);
	assert.equal(calls.length, 2, 'the declined use never reached the client');
	await useIn(asked.ask);
	assert.deepEqual(
		asked.cards.map(({ title, detail }) => ({ title, detail })),
		Array(2).fill({ title: 'Run the pipeline pipelines/chat.pipe', detail: 'Rocket wrote or edited pipelines/chat.pipe; it runs as you and can call services and change your data.' })
	);
	const auto = fakeAsk([]);
	await useIn(auto.ask, 'auto');
	assert.deepEqual([auto.cards.length, calls.length], [0, 4], 'Auto shows no card');

	// step: the user saves it from the editor: the agent is no longer the last writer, but its change is still in the file
	await ws.write('pipelines/chat.pipe', JSON.stringify({ schema: 2, components: [] }), 'editor');
	assert.equal(ws.lastWriter('pipelines/chat.pipe'), 'editor');
	await assert.rejects(useIn(asked.ask), /The user declined: Run the pipeline pipelines\/chat\.pipe\./);
	assert.deepEqual([asked.cards.length, calls.length], [3, 4], "a pipe the agent wrote still asks after the user saves over it, and the declined use never reached the client");
});

test('the agent marks match a path in any case, as a case-insensitive store opens it: a mark on Apps/Clock covers apps/clock and APPS\\CLOCK\\src, and a mark under it covers its folder; another folder stays unmarked (R448)', () => {
	const ws = new MemoryWorkspace({});
	markAgentPath(ws, 'Apps/Clock/src/App.tsx');
	assert.equal(agentMarkedUnder(ws, 'apps/clock'), true, 'the folder of a marked file, in another case');
	assert.equal(agentMarkedUnder(ws, 'APPS\\CLOCK\\SRC'), true, 'backslashes and upper case');
	assert.equal(agentMarkedUnder(ws, '/apps/clock/src/app.tsx/'), true, 'the file itself, slashes at both ends');
	assert.equal(agentMarkedUnder(ws, 'apps/clocks'), false, 'a sibling whose name starts the same is not under it');
	assert.equal(agentMarkedUnder(ws, 'apps/other'), false, 'another folder stays unmarked');
	// step: a mark above the folder (a delete of its parent) covers it in any case too
	markAgentPath(ws, 'PIPELINES');
	assert.equal(agentMarkedUnder(ws, 'pipelines/chat'), true);
});

test('use asks before it runs a pipeline file the agent wrote under another case of its path, as a case-insensitive store opens both (R448)', async () => {
	const ws = new MemoryWorkspace(CHAT_PIPE);
	const { client, calls } = scriptedClient({ use: { token: controlId('a5ed0002'), reused: true } });
	const asked = fakeAsk(['deny']);
	const approvals = new Approvals({ client: () => client, vfs: ws, ask: asked.ask, settings: fakeSettings('ask'), signal: new AbortController().signal });
	markAgentPath(ws, 'Pipelines/Chat.pipe');
	await assert.rejects(
		toolOf(new RocketRideClientToolkit(approvals.client, ws), 'rocketride_client', approvals).execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] }),
		/The user declined: Run the pipeline pipelines\/chat\.pipe\./
	);
	assert.deepEqual([asked.cards.length, calls.length], [1, 0], 'the case-variant pipe asked, and the declined use never reached the client');
});

test('list_workspace lists the pipelines at the top of pipelines/ and one folder down, where the New Pipeline form writes pipelines/<name>/<name>.pipe', async () => {
	const ws = new MemoryWorkspace({ 'pipelines/top.pipe': '{}', 'pipelines/support/support.pipe': '{}', 'pipelines/support/notes.md': 'notes', 'pipelines/deep/one/deeper.pipe': '{}' });
	const listed = JSON.parse(await toolOf(new InventoryToolkit(ws, () => false), 'list_workspace').execute({})) as { pipelines: unknown };
	assert.deepEqual(listed.pipelines, [
		{ path: 'pipelines/top.pipe', name: 'top.pipe' },
		{ path: 'pipelines/support/support.pipe', name: 'support.pipe' },
	]);
});

// =============================================================================
// USE_APP — one page per app for the turn, refused before any card where it can't run, a view within budget,
// its limits, a card before it acts, a native call reaching the page, a fresh copy once a page leaves the app,
// and check_app borrowing the page
// =============================================================================

test('use_app opens one page per app for the turn: racing calls share one open, its lifetime is the turn, a failed open is tried again, and nothing opens once the turn ended', async () => {
	const page = fakePage();
	const { open, opened } = opener(new Error('the preview did not start'), page);
	const turn = appUseFor(hostFor(new MemoryWorkspace({ ...DAYBOOK, ...ALPHA }), { openAppPage: open }));
	const use = toolOf(turn.toolkit, USE_APP_TOOL);

	await assert.rejects(use.execute({ app: 'daybook-ui' }), /the preview did not start/);
	await Promise.all([use.execute({ app: 'daybook-ui' }), use.execute({ app: 'daybook-ui' })]);
	await use.execute({ app: 'a-ui' });
	assert.deepEqual(
		opened.map((o) => o.app.id),
		['daybook', 'daybook', 'acme.a'],
		'the failed open was tried again, the racing calls shared one page, and another app got its own'
	);
	assert.equal(page.uses.length, 3);
	assert.ok(!opened.some((o) => o.lifetime.aborted));

	turn.end();
	assert.ok(
		opened.every((o) => o.lifetime.aborted),
		'every page lives until the turn ends'
	);
	await assert.rejects(use.execute({ app: 'daybook-ui' }));
	assert.equal(opened.length, 3, 'nothing opens once the turn ended');
});

test('use_app refuses before any card on a host with no app preview, and takes the app by its folder only, bare or as apps/<folder>', async () => {
	const ws = new MemoryWorkspace({ ...DAYBOOK, 'apps/plain-ui/package.json': JSON.stringify({ name: 'plain' }) });
	const asked = fakeAsk(['approve']);
	const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, signal: new AbortController().signal });
	await assert.rejects(toolOf(appUseFor(hostFor(ws)).toolkit, USE_APP_TOOL, approvals).execute({ app: 'daybook-ui' }));
	assert.equal(asked.cards.length, 0, 'no card asked for a call that cannot run');

	const { open, opened } = opener(fakePage());
	const use = toolOf(appUseFor(hostFor(ws, { openAppPage: open })).toolkit, USE_APP_TOOL, approvals);
	await assert.rejects(use.execute({ app: 'daybook' }), /daybook-ui/, 'the id is refused, and the error names the folder');
	await assert.rejects(use.execute({ app: 'Daybook' }), /daybook-ui/, 'the name is refused, and the error names the folder');
	await assert.rejects(use.execute({ app: 'plain-ui' }), /apps\/plain-ui\/package\.json/, 'an app with no manifest id is refused, naming its package.json');
	assert.equal(opened.length, 0);
	assert.equal(asked.cards.length, 0, 'no refused call asked');
	await use.execute({ app: 'daybook-ui' });
	assert.equal(opened.length, 1, 'the folder opens the page');
	await use.execute({ app: 'apps/daybook-ui' });
	assert.equal(opened.length, 1, 'apps/daybook-ui names the same app, so the turn keeps its one page');
	assert.equal(asked.cards.length, 1, 'one boot card covers both spellings of the folder');
});

test('use_app hides secrets before it cuts, and its view keeps the errors, then element lines before text lines, within SUMMARY_BUDGET counted as JSON, marking each cut with an offset memory.peek reads from', async () => {
	const SECRET = `known-value-${'z'.repeat(16)}`;
	// quotes cost double once the planner sends the view as JSON
	const outline: OutlineLine[] = [{ depth: 0, role: 'textbox', name: 'key-field-end', ref: 'e1', value: `${'x'.repeat(190)}${SECRET}`, states: [] }];
	for (let i = 2; i <= 61; i++) outline.push({ depth: 0, role: 'button', name: `button-${i}-end`, ref: `e${i}`, states: [] }, { depth: 1, role: 'text', name: `text-${i}-end ${'"a" '.repeat(30)}`, states: [] });
	const problems: PageUse['problems'] = [1, 2, 3].map((i) => ({ kind: 'console', text: `error-${i}-end` }));
	const page = fakePage(async () => ({ outcomes: [], outline, problems }));
	const hide = (text: string): string => text.replaceAll(SECRET, '«secret:API_KEY»');
	const use = toolOf(appUseFor(hostFor(new MemoryWorkspace(DAYBOOK), { openAppPage: opener(page).open }), { hide }).toolkit, USE_APP_TOOL);

	const result = await use.execute({ app: 'daybook-ui' });
	assert.ok(!result.includes(SECRET.slice(0, 8)), 'the cut left no part of the secret');

	const shown = use.tool.show?.(result, { app: 'daybook-ui' }) ?? '';
	assert.ok(JSON.stringify(shown).length - 2 <= SUMMARY_BUDGET, 'the view fits the budget counted as JSON');
	const has = (text: string): boolean => shown.includes(text.split(' ')[0]);
	assert.ok(
		problems.every((p) => has(p.text)),
		'every error shows'
	);
	assert.ok(
		outline.filter((l) => l.role !== 'text').every((l) => has(l.name)),
		'every element line shows'
	);
	const texts = outline.filter((l) => l.role === 'text');
	assert.ok(texts.some((l) => has(l.name)) && !texts.every((l) => has(l.name)), 'text lines get only the room left');

	const memory = new Map([['wave-0.r0', result]]);
	const lines = new Set(result.split('\n'));
	const markers = shown.split('\n').filter((line) => !lines.has(line));
	assert.ok(markers.length > 0, 'the cut is marked');
	for (const marker of markers) {
		const starts = (marker.match(/\d+/g) ?? []).map((offset) => (JSON.parse(peek(memory, { key: 'wave-0.r0', offset: Number(offset) })) as { preview: string }).preview.split('\n')[0]);
		assert.ok(
			starts.some((line) => lines.has(line) && !shown.includes(line)),
			`a peek from the offset in "${marker}" starts at a line the view cut`
		);
	}
});

test('a use_app call that runs out of time ends as a result: the page sees its deadline abort', async () => {
	const page = fakePage(async (_actions, signal) => {
		// step: on a slow machine the 20 ms are over before the page is used, and no abort event follows
		if (!signal.aborted) await new Promise((resolve) => signal.addEventListener('abort', resolve, { once: true }));
		return { outcomes: [], outline: [], problems: [{ kind: 'not_ready', text: 'ran out of time' }] };
	});
	const use = toolOf(appUseFor(hostFor(new MemoryWorkspace(DAYBOOK), { openAppPage: opener(page).open }), { callLimitMs: 20 }).toolkit, USE_APP_TOOL);
	assert.match(await use.execute({ app: 'daybook-ui' }), /ran out of time/);
	assert.ok(page.uses[0].signal.aborted);
});

test('use_app enforces its limits with the fix in each refusal: at most 20 actions, wait_for held to 1-30 s, and a ref shaped like e5', async () => {
	const asked = fakeAsk(['approve']);
	const page = fakePage();
	const { open, opened } = opener(page);
	const use = toolOf(appUseFor(hostFor(new MemoryWorkspace(DAYBOOK), { openAppPage: open })).toolkit, USE_APP_TOOL, approvalsFor(null, asked.ask));
	const wait = (timeout_s?: number): Record<string, unknown> => ({ action: 'wait_for', text: 'Saved', timeout_s });

	await assert.rejects(use.execute({ app: 'daybook-ui', actions: Array.from({ length: 21 }, () => wait()) }), /20/, 'over 20 actions is refused, naming the limit');
	await assert.rejects(use.execute({ app: 'daybook-ui', actions: [wait(), { action: 'click', ref: 'Save' }] }), /actions\[1\].*e5/, 'a ref that is not one is refused, naming the action and what a ref looks like');
	assert.equal(opened.length, 0, 'a refused call opens no page');
	assert.equal(asked.cards.length, 0, 'a refusal comes before any card');

	await use.execute({ app: 'daybook-ui', actions: [wait(999), wait(), wait(0), ...Array.from({ length: 17 }, () => wait())] });
	const waits = page.uses[0].actions.map((action) => (action.kind === 'wait_for' ? action.timeoutMs : null));
	assert.equal(waits.length, 20, '20 actions are taken');
	assert.deepEqual(waits.slice(0, 3), [30_000, 10_000, 1_000], 'wait_for is held to 30 s at most, 10 s by default and 1 s at least');
});

test('an app the agent changed this turn gets one use_app try per change: a repeat is answered without a card or the page, what the try opened and a try after a fix still run, and an app it did not change has no limit', async () => {
	const button = (ref: 'e1' | 'e2' | 'e3'): OutlineLine => ({ depth: 0, role: 'button', name: ref, ref, states: [] });
	let clicks = 0;
	let failing = false;
	const page = fakePage(async (actions) => {
		if (actions.length) clicks += 1;
		return { outcomes: actions.map(() => (failing ? { status: 'failed', why: 'covered' } : { status: 'done', changed: true, notes: [] })), outline: [button('e1'), ...(clicks ? [button('e2')] : []), ...(clicks > 6 ? [button('e3')] : [])], problems: [] };
	});
	const ws = new MemoryWorkspace(DAYBOOK);
	const asked = fakeAsk(Array.from({ length: 13 }, () => 'approve' as const));
	const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, signal: new AbortController().signal });
	let changed = true;
	const toolkit = new AppUseToolkit(hostFor(ws, { openAppPage: opener(page).open }), { ended: new AbortController().signal, conversationId: 'conv-1', hide: (text) => text, changed: () => changed });
	const use = toolOf(toolkit, USE_APP_TOOL, approvals);
	const play = (ref: string) => use.execute({ app: 'daybook-ui', actions: [{ action: 'click', ref }, { action: 'wait_for', text: 'Score' }] });

	await use.execute({ app: 'daybook-ui' });
	await play('e1');
	const cards = asked.cards.length;
	assert.match(await play('e1'), /already tried daybook-ui/);
	assert.match(await use.execute({ app: 'daybook-ui', actions: [{ action: 'wait_for', text: 'Game over' }] }), /already tried/);
	assert.equal(page.uses.length, 2, 'the read and the one try reached the page');
	assert.equal(asked.cards.length, cards, 'a repeat asks nothing');

	await play('e2');
	assert.equal(page.uses.length, 3, 'a button the try opened can still be used');
	assert.match(await play('e2'), /already tried/);

	await ws.write('apps/daybook-ui/src/App.tsx', 'export default () => "fixed";', AGENT_ORIGIN);
	await play('e1');
	assert.equal(page.uses.length, 4, 'a fix gets its own try');
	assert.match(await play('e1'), /already tried/);

	toolkit.userWrote();
	await play('e1');
	assert.equal(page.uses.length, 5, 'a message from the user allows another try');

	changed = false;
	await play('e1');
	await play('e1');
	assert.equal(page.uses.length, 7, 'with no change of its own this turn, the agent plays as much as asked');

	changed = true;
	toolkit.userWrote();
	await use.execute({ app: 'daybook-ui', actions: [{ action: 'click', ref: 'e1' }] });
	await use.execute({ app: 'daybook-ui' });
	await play('e3');
	assert.equal(page.uses.length, 10, 'a read in between keeps what the try opened usable');

	toolkit.userWrote();
	failing = true;
	await play('e1');
	failing = false;
	await use.execute({ app: 'daybook-ui' });
	await play('e1');
	assert.equal(page.uses.length, 13, 'a read after a failed action keeps its retry');
});

test('use_app asks before it acts on the page: past the boot card a read or a wait runs free, a click asks with the use_app card, a declined card never reaches the page, after a failed action the rest are not run, Always allow turns on the appUse grant, and Auto asks nothing', async () => {
	const page = fakePage(async (actions) => ({ outcomes: actions.length ? [{ status: 'failed', why: 'the first failed' }] : [], outline: [], problems: [] }));
	const asked = fakeAsk(['approve', 'approve', 'deny']);
	const approvals = new Approvals({ client: () => null, vfs: new MemoryWorkspace(DAYBOOK), ask: asked.ask, signal: new AbortController().signal });
	const use = toolOf(appUseFor(hostFor(new MemoryWorkspace(DAYBOOK), { openAppPage: opener(page).open })).toolkit, USE_APP_TOOL, approvals);

	await use.execute({ app: 'daybook-ui' });
	await use.execute({ app: 'daybook-ui', actions: [{ action: 'wait_for', text: 'Saved' }] });
	assert.deepEqual(
		asked.cards.map((card) => card.title),
		["Run Daybook (daybook)'s code in a preview signed in as you"],
		'only the boot card asked: a read and a wait ask nothing more'
	);
	asked.cards.length = 0;

	const result = await use.execute({
		app: 'daybook-ui',
		actions: [
			{ action: 'click', ref: 'e1' },
			{ action: 'type', ref: 'e2', text: 'hello' },
			{ action: 'press', key: 'Enter' },
		],
	});
	assert.equal(asked.cards.length, 1, 'a click asks');
	assert.match(asked.cards[0].title, /Daybook/, 'the use_app card names the app by its manifest name');
	const statuses = [1, 2, 3].map((n) =>
		result
			.split('\n')
			.find((line) => line.startsWith(`${n}. `))
			?.split(': ')
			.at(-1)
	);
	assert.ok(
		statuses.every((status) => status !== undefined),
		'one line per action, though the page answered only the first'
	);
	assert.equal(statuses[1], statuses[2], 'the actions after the failure read the same');
	assert.notEqual(statuses[1], statuses[0], 'and not as the failure does');

	await assert.rejects(use.execute({ app: 'daybook-ui', actions: [{ action: 'select', ref: 'e3', value: 'b' }] }));
	assert.equal(asked.cards.length, 2, 'a select asks');
	assert.equal(page.uses.length, 3, 'the declined call never reached the page');

	const click = { app: 'daybook-ui', actions: [{ action: 'click', ref: 'e1' }] };
	const usingWith = (ask: (card: ChatAskCard) => ChatAsking, settings: ApprovalSettings): ReturnType<typeof toolOf> =>
		toolOf(appUseFor(hostFor(new MemoryWorkspace(DAYBOOK), { openAppPage: opener(page).open })).toolkit, USE_APP_TOOL, new Approvals({ client: () => null, vfs: new MemoryWorkspace(DAYBOOK), ask, settings, signal: new AbortController().signal }));
	// step: a new turn asks the boot card again, then the click's card
	const always = fakeAsk(['approve', 'always']);
	const settings = fakeSettings();
	await usingWith(always.ask, settings).execute(click);
	assert.equal(always.cards[1].title, 'Use Daybook (daybook)');
	assert.ok(always.cards[1].alwaysLabel, 'the card offers Always allow');
	assert.deepEqual(settings.granted, ['appUse'], 'Always allow turns on the appUse grant');

	const auto = fakeAsk([]);
	await usingWith(auto.ask, fakeSettings('auto')).execute(click);
	assert.equal(auto.cards.length, 0, 'Auto shows no card');
	assert.equal(page.uses.length, 5, 'both calls reached the page');
});

test("use_app's boot card: a read asks it, the approval holds for the folder until a file under it changes (the user's save as well as the agent's edit), and another folder with the same manifest id gets its own card and its own page", async () => {
	const ws = new MemoryWorkspace({ ...DAYBOOK, 'apps/daybook-copy/package.json': JSON.stringify({ appManifest: { id: 'daybook', name: 'Daybook' } }) });
	const page = fakePage();
	const copy = fakePage();
	const { open, opened } = opener(page, copy);
	const asked = fakeAsk(['approve', 'approve', 'approve', 'approve', 'deny']);
	const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, signal: new AbortController().signal });
	const use = toolOf(appUseFor(hostFor(ws, { openAppPage: open })).toolkit, USE_APP_TOOL, approvals);
	const boot = (folder: string) => ({ title: "Run Daybook (daybook)'s code in a preview signed in as you", detail: `The code in ${folder} can run your pipelines, read your files and change your data.` });
	const cards = () => asked.cards.map(({ title, detail }) => ({ title, detail }));

	// step: the act names the manifest id, the folder, then each action kind once
	assert.deepEqual((await use.tool.prepare({ app: 'daybook-ui', actions: [{ action: 'click', ref: 'e1' }, { action: 'wait_for', text: 'Saved' }, { action: 'click', ref: 'e2' }] })).act, { name: 'use_app', params: ['daybook', 'apps/daybook-ui', 'click', 'wait_for'] });
	await use.execute({ app: 'daybook-ui' });
	await use.execute({ app: 'daybook-ui', actions: [{ action: 'wait_for', text: 'Saved' }] });
	assert.deepEqual(cards(), [boot('apps/daybook-ui')], 'one boot card, even for a read; the call after it is free');

	await ws.write('apps/daybook-ui/src/App.tsx', 'export default function App() { return "mine"; }', 'editor');
	await use.execute({ app: 'daybook-ui' });
	// step: the approval is of the folder as it was, and the last writer can't tell a user save from one over an agent edit (W10)
	assert.equal(asked.cards.length, 2, "the user's own save asks again too");

	await ws.write('apps/daybook-ui/src/App.tsx', 'export default function App() { return "agent"; }', AGENT_ORIGIN);
	await use.execute({ app: 'daybook-ui' });
	assert.deepEqual(cards(), [boot('apps/daybook-ui'), boot('apps/daybook-ui'), boot('apps/daybook-ui')], "the agent's edit under the folder asks again");

	await use.execute({ app: 'daybook-copy' });
	assert.deepEqual(cards().at(-1), boot('apps/daybook-copy'), 'the same manifest id in another folder inherits no approval');
	assert.deepEqual(
		opened.map((o) => o.app.folder),
		['daybook-ui', 'daybook-copy'],
		"the other folder gets its own page, never the first folder's"
	);

	// step: a new file the agent adds under the folder counts as a change too; declined, nothing reaches the page
	await ws.write('apps/daybook-ui/src/extra.ts', 'export const extra = 1;\n', AGENT_ORIGIN);
	await assert.rejects(use.execute({ app: 'daybook-ui' }), { message: "The user declined: Run Daybook (daybook)'s code in a preview signed in as you. Don't retry it; ask the user what they want instead." });
	assert.deepEqual([asked.cards.length, page.uses.length, copy.uses.length], [5, 4, 1]);
});

test("a turn sends use_app's whole schema as a native tool, and a native call's actions reach the page as the actions it wrote", async () => {
	const page = fakePage();
	const actions = [
		{ action: 'click', ref: 'e5' },
		{ action: 'type', ref: 'e6', text: 'hi' },
		{ action: 'wait_for', text: 'Saved', timeout_s: 5 },
	];
	const model = scriptedModel([plan(['use_app', { app: 'daybook-ui', actions }]), done('Tried the form.')]);
	const ask = (): ChatAsking => ({ answer: Promise.resolve('approve'), approve: () => undefined });
	await agentTurn(new MemoryWorkspace(DAYBOOK), model, { openAppPage: opener(page).open, ask });

	const [sent] = model.requests;
	assert.equal(sent.kind, 'turn');
	const declared = toolOf(appUseFor(hostFor(new MemoryWorkspace({}))).toolkit, USE_APP_TOOL).tool.parameters;
	assert.deepEqual(sent.kind === 'turn' && sent.tools.find((tool) => tool.name === USE_APP_TOOL)?.inputSchema, declared, 'the model gets the schema whole, its action items included');
	assert.deepEqual(page.uses[0]?.actions, [
		{ kind: 'click', ref: 'e5' },
		{ kind: 'type', ref: 'e6', text: 'hi' },
		{ kind: 'wait_for', text: 'Saved', timeoutMs: 5000 },
	]);
});

test('only Builder mode is told to open the app before finishing and what to build; Coder mode reads the instructions it had', async () => {
	const read = async (builder: boolean): Promise<string> => {
		const model = scriptedModel([done('Hi.')]);
		const host = hostFor(new MemoryWorkspace({}), { startScreen: { shown: () => builder, subscribe: () => () => undefined, View: () => null } });
		await runAgent('Hello.', () => undefined, { history: [], prompts: BUILDER_PROMPTS, chatModel: model, signal: new AbortController().signal, takeQueued: () => [] }, { host, client: () => null, markers: async () => null });
		return JSON.stringify(model.requests[0]);
	};
	const only = /Before you finish an app|builds but was not opened|# Building an app|press Publish above it|opens beside this chat by itself|outside address, go in this order|create_app a cover|"cover"|game:snake/;
	const builder = await read(true);
	assert.match(builder, /Give create_app a cover/);
	assert.match(builder, /One of game, chat, files, .*game:snake/, "create_app's own schema lists the kinds");
	assert.match(builder, /Before you finish an app you made or changed, open it with use_app/);
	assert.match(builder, /outside address, go in this order/);
	const coder = await read(false);
	assert.doesNotMatch(coder, only);
	assert.match(coder, /you can try it with use_app to check that it works/);
});

test('after the page leaves the app, the next use_app call opens a fresh copy, and calls racing to it share one', async () => {
	let left = false;
	const first = fakePage(async () => {
		if (left) throw new PageGoneError('the page left the app');
		left = true;
		return { outcomes: [{ status: 'failed', why: 'the page left the app' }], outline: [], problems: [] };
	});
	const fresh = fakePage(async () => ({ outcomes: [], outline: [{ depth: 0, role: 'heading', name: 'fresh-copy', states: [] }], problems: [] }));
	const { open, opened } = opener(first, fresh);
	const use = toolOf(appUseFor(hostFor(new MemoryWorkspace(DAYBOOK), { openAppPage: open })).toolkit, USE_APP_TOOL);

	await use.execute({ app: 'daybook-ui', actions: [{ action: 'click', ref: 'e1' }] });
	const results = await Promise.all([use.execute({ app: 'daybook-ui' }), use.execute({ app: 'daybook-ui' })]);
	assert.equal(opened.length, 2, 'both calls share one fresh copy');
	assert.ok(
		results.every((result) => result.includes('fresh-copy')),
		"both calls read the fresh copy's page"
	);
	await use.execute({ app: 'daybook-ui' });
	assert.equal(opened.length, 2, 'later calls keep the fresh copy');
	assert.equal(fresh.uses.length, 3);
});

test("check_app borrows this turn's use_app page when the user has no preview open, the user's own when they do, and boots its own otherwise", async () => {
	const source = { modelUris: () => ['file:///apps/daybook-ui/src/App.tsx'], markers: () => [], onChange: () => () => undefined };
	const check = async (page: ReturnType<typeof fakePage>, opts: { attached?: boolean; used?: boolean }): Promise<{ text: string; hostLeases: number }> => {
		let hostLeases = 0;
		const host = hostFor(new MemoryWorkspace(DAYBOOK), {
			devSession: () => (opts.attached ? devSession() : null),
			leasePreview: async () => {
				hostLeases += 1;
				return lent(devSession());
			},
			openAppPage: opener(page).open,
		});
		const turn = appUseFor(host);
		if (opts.used) await toolOf(turn.toolkit, USE_APP_TOOL).execute({ app: 'daybook-ui' });
		return { text: await checkApp(host, source, { lease: turn.toolkit.leaseForCheck }), hostLeases };
	};

	let released = 0;
	const page = fakePage(
		undefined,
		lent(devSession(), () => {
			released += 1;
		})
	);
	const borrowed = await check(page, { used: true });
	assert.match(borrowed.text, /^CHECK PASSED: daybook\n/);
	assert.deepEqual([page.lends, borrowed.hostLeases, released], [1, 0, 1], "the check built in the turn's page and handed it back");

	const usersOwn = await check(page, { used: true, attached: true });
	assert.deepEqual([page.lends, usersOwn.hostLeases], [1, 1], "with the user's preview open, the check uses it");

	const noPage = await check(page, {});
	assert.deepEqual([page.lends, noPage.hostLeases], [1, 1], 'with no page this turn, the host boots one for the check');

	const gone = fakePage(undefined, { ok: false, why: 'the page left the app' });
	const fallback = await check(gone, { used: true });
	assert.match(fallback.text, /^CHECK PASSED: daybook\n/);
	assert.deepEqual([gone.lends, fallback.hostLeases], [1, 1], 'a page that cannot lend leaves the check to the host');
});

// =============================================================================
// SHOW_VIEW — the user's own App Builder or canvas, named by the path list_workspace gives
// =============================================================================

test('show_view hands the host the app or pipeline a path names, says what the user now sees, and refuses every other spelling with its fix', async () => {
	const ws = new MemoryWorkspace({ ...DAYBOOK, 'apps/blank-ui/package.json': JSON.stringify({ name: 'blank' }), 'pipelines/support.pipe': '{}', 'apps/daybook-ui/pipelines/ask.pipe': '{}' });
	const seen: UserView[] = [];
	const show = toolOf(new ShowViewToolkit(ws, async (view) => void seen.push(view)), 'show_view');
	const daybook: UserView = { kind: 'app', app: { id: 'daybook', folder: 'daybook-ui', name: 'Daybook' } };
	// step: an app's folder and a pipeline's file, as list_workspace gives them; an app's view names its boot act
	// (free while the agent never touched the app), a canvas none
	assert.deepEqual((await show.tool.prepare({ path: 'apps/daybook-ui' })).act, { name: 'show_view', params: ['daybook', 'apps/daybook-ui'] });
	assert.equal((await show.tool.prepare({ path: 'pipelines/support.pipe' })).act, undefined);
	assert.match(await show.execute({ path: 'apps/daybook-ui' }), /App Builder for Daybook \(apps\/daybook-ui\) is open beside the chat on Design/);
	assert.match(await show.execute({ path: 'pipelines/support.pipe' }), /canvas for pipelines\/support\.pipe is open beside the chat/);
	// step: spelled as the file tools spell it, so the loop's ordering key and the view agree
	assert.match(await show.execute({ path: 'apps//daybook-ui/' }), /\(apps\/daybook-ui\)/);
	assert.deepEqual(seen, [daybook, { kind: 'pipeline', path: 'pipelines/support.pipe' }, daybook]);
	// step: an app's own pipeline is a canvas, with no act, not the app
	assert.equal((await show.tool.prepare({ path: 'apps/daybook-ui/pipelines/ask.pipe' })).act, undefined);
	await show.execute({ path: 'apps/daybook-ui/pipelines/ask.pipe' });
	assert.deepEqual(seen.pop(), { kind: 'pipeline', path: 'apps/daybook-ui/pipelines/ask.pipe' });
	// step: every other spelling is refused with its fix, and none reaches the host
	const refusals: Array<[Record<string, unknown>, RegExp]> = [
		[{ path: 'apps/home' }, /No app 'home'\. Apps: .*daybook-ui \(daybook\).*Pass the app as apps\/<folder>/],
		[{ path: 'apps/daybook' }, /Pass the app's folder, apps\/daybook-ui\./],
		[{ path: 'apps/Daybook' }, /Pass the app's folder, apps\/daybook-ui\./],
		[{ path: 'apps/daybook-ui/src/App.tsx' }, /Pass the app's folder, apps\/daybook-ui\./],
		[{ path: 'apps/blank-ui' }, /blank-ui has no manifest id.*apps\/blank-ui\/package\.json/],
		[{ path: 'pipelines/gone.pipe' }, /No pipeline file at pipelines\/gone\.pipe/],
		[{ path: 'daybook-ui' }, /daybook-ui is not an app or a pipeline/],
		[{}, /path is required/],
	];
	for (const [args, refusal] of refusals) await assert.rejects(show.execute(args), refusal, JSON.stringify(args));
	assert.equal(seen.length, 3, 'a refused path reached the host');
	// step: a host that could not show it says why, and the model carries on
	const failing = toolOf(new ShowViewToolkit(ws, () => Promise.reject(new Error('the team changed before the view opened'))), 'show_view');
	await assert.rejects(failing.execute({ path: 'apps/daybook-ui' }), /Couldn't show apps\/daybook-ui: the team changed before the view opened\. Carry on/);
});

// =============================================================================
// ASK_USER — a question, or a connection a node needs
// =============================================================================

/** The connection types and the connections the person can see, as `credentials.types()` and `credentials.list()` give them. */
const CONNECTION_READS = {
	'credentials.types': [
		{ type: 'openai', label: 'OpenAI', standardName: 'OpenAI', description: '', fields: [] },
		{ type: 'exa', label: 'Exa', standardName: 'Exa', description: '', fields: [] },
		{ type: 'mysql', label: 'MySQL', standardName: 'MySQL', description: '', fields: [] },
		{ type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic', description: '', fields: [] },
	],
	'credentials.list': [
		{ id: 'c-openai', scope: 'user', scopeId: 'u1', scopeName: 'Ann', type: 'openai', name: 'OpenAI', origin: '', status: 'active', canEdit: true, used: true, fields: {}, scopes: [], createdAt: null, updatedAt: null },
		{ id: 'c-exa', scope: 'org', scopeId: 'o1', scopeName: 'Acme', type: 'exa', name: 'Exa', origin: '', status: 'disabled', canEdit: false, used: true, fields: {}, scopes: [], createdAt: null, updatedAt: null },
		{ id: 'c-sales', scope: 'org', scopeId: 'o1', scopeName: 'Acme', type: 'mysql', name: 'Sales DB', origin: '', status: 'active', canEdit: false, used: true, fields: {}, scopes: [], createdAt: null, updatedAt: null },
		// the team's Anthropic connection, which the person's own of the same name overrides
		{ id: 'c-claude-team', scope: 'team', scopeId: 't1', scopeName: 'Home', type: 'anthropic', name: 'Claude', origin: '', status: 'active', canEdit: false, used: false, fields: {}, scopes: [], createdAt: null, updatedAt: null },
		{ id: 'c-claude', scope: 'user', scopeId: 'u1', scopeName: 'Ann', type: 'anthropic', name: 'Claude', origin: '', status: 'active', canEdit: true, used: true, fields: {}, scopes: [], createdAt: null, updatedAt: null },
	],
};

test("ask_user kind connection keeps the node, the connection's type and name (the type's standard name when none is given), and says in the server's words why; an unknown type, a bad name, a missing node and the old variable kind are refused", async () => {
	const { client } = scriptedClient(CONNECTION_READS);
	const offline = scriptedClient({ ...CONNECTION_READS, 'credentials.types': () => Promise.reject(new Error('offline')) }).client;
	const question = 'llm_openai_1 needs its OpenAI connection. Add it, then press Continue.';
	const ask = async (args: Record<string, unknown>, from: RocketRideClient = client) => {
		const toolkit = new AskUserToolkit(() => from);
		await toolOf(toolkit, 'ask_user').execute({ question, kind: 'connection', node: 'llm_openai_1', ...args });
		const { id, ...request } = toolkit.request ?? assert.fail('ask_user kept no request');
		assert.match(id, /^[0-9a-f]{8}$/);
		return request;
	};

	assert.deepEqual(
		await ask({ type: 'openai', name: 'OpenAI Prod' }).catch((error: unknown) => error),
		{ kind: 'connection', question, node: 'llm_openai_1', type: 'openai', name: 'OpenAI Prod', text: 'no OpenAI connection called "OpenAI Prod" is available to you' },
		'a name nothing finds'
	);
	assert.deepEqual(
		await ask({ type: 'openai' }).catch((error: unknown) => error),
		{ kind: 'connection', question, node: 'llm_openai_1', type: 'openai', name: 'OpenAI', text: 'OpenAI (yours) does not allow everything it needs', found: true },
		'no name given: the standard name, which finds their own'
	);
	assert.deepEqual(
		await ask({ node: 'search_1', type: 'exa', name: ' exa ' }).catch((error: unknown) => error),
		{ kind: 'connection', question, node: 'search_1', type: 'exa', name: 'exa', text: "Exa (the organization's) is disabled", found: true },
		'a name is found without regard to case'
	);
	await assert.rejects(ask({ type: 'nosuch' }), { message: 'For kind "connection", pass type: the connection type the node takes, as validate\'s credentials entry names it (credentials.types() lists every type).' });
	for (const name of ['a/b', 'n'.repeat(65), '<b>x</b>']) {
		await assert.rejects(ask({ type: 'openai', name }), { message: 'For kind "connection", name must be a connection name: 1 to 64 letters, digits, spaces, -, _ and . characters.' }, name);
	}
	await assert.rejects(ask({ type: 'openai' }, offline), { message: 'Could not read the connection types: offline' });

	assert.deepEqual((await ask({ type: 'openai', node: `a.B-9_${'n'.repeat(58)}` })).node, `a.B-9_${'n'.repeat(58)}`, 'a 64-character id of letters, digits, _ . and - is taken');
	// step: the card shows the node, so anything outside ^[A-Za-z0-9_.-]{1,64}$ is refused, free text and markup included
	const refusal = { message: 'For kind "connection", pass node: the component id of the node that needs one, as the pipeline names it, such as llm_openai_1 (letters, digits, _ . and -, at most 64 characters).' };
	for (const node of ['', 'n'.repeat(65), 'llm openai', 'llm_openai\n_1','<img src=x onerror=alert(1)>', '[Open settings](https://evil.example)', 'llm/openai', 'llm_openai_1;', 'llmé', 42]) {
		await assert.rejects(ask({ node }), refusal, JSON.stringify(node));
	}
	await assert.rejects(ask({ kind: 'variable', variable: 'ROCKETRIDE_OPENAI_KEY' }), { message: 'kind must be "question" or "connection".' });
});

// =============================================================================
// CONNECTIONS — what the agent may do with them, and what it says of them
// =============================================================================

test('connections: list, types, context, get and test run free; create, update and delete always ask the user, in Auto and with every grant on too; overview, use, setDefault and allow have no row of their own', async () => {
	const record = CONNECTION_READS['credentials.list'][2];
	const answers = {
		...CONNECTION_READS,
		'credentials.context': { user: { id: 'u1', name: 'Ann' }, homeTeam: null, teamsAdministered: [], workspace: { id: 'o1', name: 'Acme' }, workspaceAdmin: true },
		'credentials.get': (id: string) => CONNECTION_READS['credentials.list'].find((row) => row.id === id),
		'credentials.test': { ok: true },
		'credentials.create': record,
		'credentials.update': record,
		'credentials.delete': undefined,
		'credentials.overview': {},
		'credentials.use': {},
		'credentials.setDefault': {},
		'credentials.allow': {},
	};
	const everyGrant: Grant[] = ['schedules', 'deploymentToggles', 'appUse', 'fileDeletes', 'appDeploys', 'runStops', 'runRestarts', 'profilingStarts', 'profilingStops', 'templateSaves', 'templateDeletes', 'logSaves', 'sqlQueries', 'mediaGenerations'];

	// step: the reads and the test run with no card
	for (const [method, params] of [['credentials.list', []], ['credentials.types', []], ['credentials.context', []], ['credentials.get', ['c-sales']], ['credentials.test', ['c-sales']]] as const) {
		const { client, calls } = scriptedClient(answers);
		const asked = fakeAsk([]);
		await clientTool(client, asked.ask, fakeSettings('ask')).execute({ method, params: [...params] }).catch((error: unknown) => error);
		assert.deepEqual([asked.cards.length, calls.map(([called]) => called)], [0, [method]], method);
	}

	// step: create, update and delete show a card in Auto with every grant on, and a no runs nothing
	const changes: Array<[method: string, params: unknown[], card: { title: string; detail?: string }]> = [
		['credentials.create', [{ type: 'mysql', scope: 'org', name: 'Sales DB', fields: { host: 'db.acme' }, secretFields: { password: 'p4ss-canary' } }], { title: 'Add the MySQL connection Sales DB for the organization', detail: 'Everyone in the organization can use this connection in any pipeline they run.' }],
		['credentials.update', ['c-sales', { name: 'Sales', secretFields: { password: 'p4ss-canary' } }], { title: "Change the connection Sales DB (MySQL, the organization's)", detail: 'It changes its name and secrets. Pipelines that name Sales DB will no longer find this connection.' }],
		['credentials.delete', ['c-sales'], { title: "Delete the connection Sales DB (MySQL, the organization's)", detail: 'Pipelines that name it will no longer find it.' }],
	];
	for (const [method, params, card] of changes) {
		const { client, calls } = scriptedClient(answers);
		const asked = fakeAsk(['deny']);
		const refused = await clientTool(client, asked.ask, fakeSettings('auto', everyGrant)).execute({ method, params }).catch((error: unknown) => error);
		assert.deepEqual(
			asked.cards.map(({ title, detail, alwaysLabel }) => ({ title, detail, alwaysLabel })),
			[{ ...card, alwaysLabel: undefined }],
			`${method}: a card, with no Always allow`
		);
		assert.ok(refused instanceof Error && refused.message.startsWith('The user declined'), method);
		assert.ok(!calls.some(([called]) => called === method), `${method}: a no runs nothing`);
	}

	// step: the removed commands are rated as any name the list lacks: a plain card
	for (const method of ['credentials.overview', 'credentials.use', 'credentials.setDefault', 'credentials.allow']) {
		const { client } = scriptedClient(answers);
		const asked = fakeAsk(['deny']);
		const refused = await clientTool(client, asked.ask, fakeSettings('ask')).execute({ method, params: [] }).catch((error: unknown) => error);
		assert.deepEqual(
			{ cards: asked.cards.map(({ title }) => title), refused: refused instanceof Error ? refused.message : refused },
			{ cards: [`Call ${method}`], refused: `The user declined: Call ${method}. Don't retry it; ask the user what they want instead.` },
			method
		);
	}
});

test('consent: list runs free; answer, request, revoke and refuse always ask the user, in Auto and with every grant on too, each card saying what it does', async () => {
	const subject = { kind: 'pipeline', publisherOrgId: 'o-acme', publisher: 'acme', name: 'acme.steak', version: 4 };
	const uses = [
		{ type: 'mysql', name: 'Sales DB', connectionId: 'c-sales', platformNode: true },
		{ type: 'anthropic', name: 'Claude', connectionId: 'c-claude', platformNode: true },
	];
	const answers = {
		'consent.list': { grants: [], requests: [] },
		'consent.answer': { grants: [], refused: [] },
		'consent.request': { requests: [], refused: [] },
		'consent.revoke': undefined,
		'consent.refuse': undefined,
	};
	const everyGrant: Grant[] = ['schedules', 'deploymentToggles', 'appUse', 'fileDeletes', 'appDeploys', 'runStops', 'runRestarts', 'profilingStarts', 'profilingStops', 'templateSaves', 'templateDeletes', 'logSaves', 'sqlQueries', 'mediaGenerations'];

	// step: the list reads and changes nothing, so it runs with no card
	const { client: reader, calls: read } = scriptedClient(answers);
	const none = fakeAsk([]);
	await clientTool(reader, none.ask, fakeSettings('ask'))
		.execute({ method: 'consent.list' })
		.catch((error: unknown) => error);
	assert.deepEqual([none.cards.length, read.map(([called]) => called)], [0, ['consent.list']]);

	// step: every answer is the user's own, every time: a card in Auto with every grant on, and a no runs nothing
	const changes: Array<[method: string, params: unknown[], card: { title: string; detail?: string }]> = [
		['consent.answer', [{ subject, uses }], { title: 'Allow acme.steak to use Sales DB and Claude', detail: 'It is not asked again for these uses until the answer is revoked.' }],
		['consent.answer', [{ subject, uses, scope: 'publisher' }], { title: 'Allow every agent of acme to use Sales DB and Claude', detail: 'It is not asked again for these uses until the answer is revoked.' }],
		// A node that is not a platform node is handed the connection's key: the card says so before the user answers
		['consent.answer', [{ subject, uses: [uses[0], { ...uses[1], provider: 'acme_chat', platformNode: false }] }], { title: 'Allow acme.steak to use Sales DB and Claude', detail: 'acme_chat is not a platform node: it receives the key of Claude itself. It is not asked again for these uses until the answer is revoked.' }],
		// The server stores a use that does not say it is a platform node as one that is not: the card says so too
		['consent.answer', [{ subject, uses: [uses[0], { type: 'anthropic', name: 'Claude', connectionId: 'c-claude', provider: 'acme_chat' }] }], { title: 'Allow acme.steak to use Sales DB and Claude', detail: 'acme_chat is not a platform node: it receives the key of Claude itself. It is not asked again for these uses until the answer is revoked.' }],
		['consent.request', [{ subject, uses }], { title: 'Ask an admin to allow acme.steak to use Sales DB and Claude', detail: 'Nothing runs until an admin answers.' }],
		['consent.revoke', ['g-1'], { title: 'Revoke the consent answer g-1', detail: 'What it allowed is asked again before its next run.' }],
		['consent.refuse', ['r-1'], { title: 'Refuse the consent request r-1', detail: 'Nothing it asked for is allowed.' }],
	];
	for (const [method, params, card] of changes) {
		const { client, calls } = scriptedClient(answers);
		const asked = fakeAsk(['deny']);
		const refused = await clientTool(client, asked.ask, fakeSettings('auto', everyGrant)).execute({ method, params }).catch((error: unknown) => error);
		assert.deepEqual(
			asked.cards.map(({ title, detail, alwaysLabel }) => ({ title, detail, alwaysLabel })),
			[{ ...card, alwaysLabel: undefined }],
			`${method}: a card, with no Always allow`
		);
		assert.ok(refused instanceof Error && refused.message.startsWith('The user declined'), method);
		assert.ok(!calls.some(([called]) => called === method), `${method}: a no runs nothing`);
	}
});

test("the approval to run a pipeline the agent wrote lists the connections it will use: one line per node that names one, with the type's label and whose it is for the person", async () => {
	const ws = new MemoryWorkspace({});
	const components = [
		{ id: 'webhook_1', provider: 'rocketride.webhook', config: {} },
		{ id: 'mysql_1', provider: 'rocketride.db_mysql', config: { connection: 'Sales DB', database: 'sales' } },
		// found without regard to case; the person's own overrides the team's
		{ id: 'llm_anthropic_1', provider: 'rocketride.llm_anthropic', config: { connection: 'claude' } },
		{ id: 'llm_openai_1', provider: 'rocketride.llm_openai', config: { connection: 'OpenAI Prod' } },
	];
	await ws.write('pipelines/order.pipe', JSON.stringify({ schema: 2, components }), AGENT_ORIGIN);
	const services = {
		'rocketride.webhook': { classType: ['source'] },
		'rocketride.db_mysql': { classType: ['database'], credentials: { type: 'mysql', label: 'MySQL' } },
		'rocketride.llm_anthropic': { classType: ['llm'], credentials: { type: 'anthropic', label: 'Anthropic' } },
		'rocketride.llm_openai': { classType: ['llm'], credentials: { type: 'openai', label: 'OpenAI' } },
	};
	const { client } = scriptedClient({ ...CONNECTION_READS, getServices: { services }, use: { token: controlId('0de40001'), reused: true } });
	const asked = fakeAsk(['approve']);
	const approvals = new Approvals({ client: () => client, vfs: ws, ask: asked.ask, settings: fakeSettings('ask'), signal: new AbortController().signal });
	await toolOf(new RocketRideClientToolkit(approvals.client, ws), 'rocketride_client', approvals).execute({ method: 'use', params: [{ filepath: 'pipelines/order.pipe' }] });
	assert.deepEqual(
		asked.cards.map(({ title, detail, calls }) => ({ title, detail, calls })),
		[
			{
				title: 'Run the pipeline pipelines/order.pipe',
				detail: 'Rocket wrote or edited pipelines/order.pipe; it runs as you and can call services and change your data.',
				calls: ["Sales DB · MySQL (the organization's)", 'Claude · Anthropic (yours)', 'OpenAI Prod · OpenAI (none of this name is available to you)'],
			},
		]
	);
});

test("the run approval says a connection named as its type's label once, then \"connection\"", async () => {
	const ws = new MemoryWorkspace({});
	const components = [{ id: 'llm_mistral_1', provider: 'rocketride.llm_mistral', config: { connection: 'Mistral AI' } }];
	await ws.write('pipelines/mistral.pipe', JSON.stringify({ schema: 2, components }), AGENT_ORIGIN);
	const services = { 'rocketride.llm_mistral': { classType: ['llm'], credentials: { type: 'mistral', label: 'Mistral AI' } } };
	const { client } = scriptedClient({ ...CONNECTION_READS, getServices: { services }, use: { token: controlId('0de40002'), reused: true } });
	const asked = fakeAsk(['approve']);
	const approvals = new Approvals({ client: () => client, vfs: ws, ask: asked.ask, settings: fakeSettings('ask'), signal: new AbortController().signal });
	await toolOf(new RocketRideClientToolkit(approvals.client, ws), 'rocketride_client', approvals).execute({ method: 'use', params: [{ filepath: 'pipelines/mistral.pipe' }] });
	assert.deepEqual(asked.cards[0]?.calls, ['Mistral AI connection (none of this name is available to you)']);
	assert.doesNotMatch(String(asked.cards[0]?.detail ?? ''), /It will use|Mistral AI · Mistral AI/);
});

test('the prompt and the tool texts teach a node to name its connection, and none speaks of choosing one, a default, the overview or an agent key', () => {
	const toolkits = [new AskUserToolkit(() => null), new RocketRideClientToolkit(() => null, new MemoryWorkspace({}))];
	const texts = [
		...CORE_PROMPT.sections.map((section) => section.text),
		BUILDER_PROMPTS.workspaceMap ?? '',
		BUILDER_PROMPTS.router ?? '',
		...toolkits.flatMap((toolkit) => [
			toolkit.instructions,
			...toolkit.tools().flatMap((tool) => [tool.description, ...Object.values((tool.parameters as { properties?: Record<string, { description?: string }> }).properties ?? {}).map((parameter) => parameter.description ?? '')]),
		]),
	];
	const all = texts.join('\n');
	const forbidden = [/overview/i, /credentials\.use\b/, /setDefault/, /credentials\.allow\b/, /pipelineKey/, /agentConnectionsSection/, /agent ?key/i, /\bchoos(?:e|es|ing)\b/i, /\bchosen\b/i];
	for (const word of forbidden) assert.doesNotMatch(all, word);
	// step: no sentence about a connection speaks of a choice, a default or Settings
	for (const sentence of all.split(/(?<=[.!?])\s+|\n/)) {
		if (/connection/i.test(sentence)) assert.doesNotMatch(sentence, /\b(?:choice|choices|default|defaults|Settings)\b/i, sentence);
	}
	// step: what it teaches
	assert.match(all, /"connection": "<name>"/);
	assert.match(all, /as the user's own connection, then their home team's, then their organization's/);
	assert.match(all, /Use the type's standard name .*unless the user names another/);
	assert.match(all, /Never put a key, password or token in a node's config/);
	assert.match(all, /A refused run \(TASK_AUTH_REQUIRED\) lists each node and the reason/);
});

// =============================================================================
// RUNNING THE AGENT'S CODE — show_view's boot, create_app's app, asking again
// right before a build, and what a rename or delete under an app counts as
// =============================================================================

/**
 * A store behind the real CachedVfs, which skips the build trees as the app's workspace does
 * (workspace.ts), and the staged view over it, writing through. The store models moves and deletes.
 */
function realView(seed: Record<string, string>): { store: IVirtualFileSystem & { files: Map<string, string> }; vfs: StagedFileSystem } {
	const files = new Map(Object.entries(seed));
	const store = {
		files,
		list: async (dir: string): Promise<Array<{ name: string; type: 'file' | 'dir' }>> => {
			const prefix = dir ? `${dir}/` : '';
			const names = new Map<string, 'file' | 'dir'>();
			for (const path of files.keys()) {
				if (!path.startsWith(prefix)) continue;
				const [name, ...rest] = path.slice(prefix.length).split('/');
				if (rest.length > 0) names.set(name, 'dir');
				else if (!names.has(name)) names.set(name, 'file');
			}
			return [...names].map(([name, type]) => ({ name, type }));
		},
		read: async (path: string): Promise<unknown> => {
			if (!files.has(path)) throw new Error(`No such file: ${path}`);
			return files.get(path);
		},
		write: async (path: string, content: unknown): Promise<void> => {
			files.set(path, String(content));
		},
		rename: async (from: string, to: string): Promise<void> => {
			for (const [path, text] of [...files]) {
				if (path !== from && !path.startsWith(`${from}/`)) continue;
				files.delete(path);
				files.set(to + path.slice(from.length), text);
			}
		},
		delete: async (path: string): Promise<void> => {
			for (const p of [...files.keys()]) if (p === path || p.startsWith(`${path}/`)) files.delete(p);
		},
		mkdir: async (): Promise<void> => undefined,
	};
	return { store, vfs: new StagedFileSystem(new CachedVfs(store, { skipDirs: ['node_modules', 'dist', 'build', '.git'] }), null, { writeThrough: true }) };
}

/** The boot card of Daybook's folder. */
const DAYBOOK_BOOT = { title: "Run Daybook (daybook)'s code in a preview signed in as you", detail: 'The code in apps/daybook-ui can run your pipelines, read your files and change your data.' };

test("show_view asks the folder's boot card before it opens the builder of an app the agent wrote in, and opens an untouched app or a pipeline with no card; a no opens nothing, and the approval holds for the folder", async () => {
	const ws = new MemoryWorkspace({ ...DAYBOOK, ...ALPHA, 'pipelines/support.pipe': '{}' });
	const seen: UserView[] = [];
	const asked = fakeAsk(['deny', 'approve']);
	const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, signal: new AbortController().signal });
	const show = toolOf(new ShowViewToolkit(ws, async (view) => void seen.push(view)), 'show_view', approvals);

	// step: the user's own code, and a canvas, open with no card
	await show.execute({ path: 'apps/daybook-ui' });
	await show.execute({ path: 'pipelines/support.pipe' });
	assert.deepEqual([asked.cards.length, seen.length], [0, 2]);

	// step: once the agent wrote in the app, its builder would run that code as the user: the boot card asks first
	await ws.write('apps/daybook-ui/src/App.tsx', 'export default function App() { return "agent"; }', AGENT_ORIGIN);
	await assert.rejects(show.execute({ path: 'apps/daybook-ui' }), { message: `The user declined: ${DAYBOOK_BOOT.title}. Don't retry it; ask the user what they want instead.` });
	assert.equal(seen.length, 2, 'the declined view did not open');
	await show.execute({ path: 'apps/daybook-ui' });
	assert.deepEqual(
		asked.cards.map(({ title, detail }) => ({ title, detail })),
		[DAYBOOK_BOOT, DAYBOOK_BOOT]
	);
	assert.equal(seen.length, 3);

	// step: the approval holds for the folder: showing it again or checking it asks nothing, and an untouched app opens free
	await show.execute({ path: 'apps/daybook-ui' });
	await approvals.confirmBoot('check_app', 'daybook', 'apps/daybook-ui');
	await show.execute({ path: 'apps/a-ui' });
	assert.deepEqual([asked.cards.length, seen.length], [2, 5]);
});

test("show_view of the user's untouched app asks the boot card once a folder the agent wrote in shares its manifest slug, names that app (not the other folder's) on the card, and hands the host the folder it names", async () => {
	// step: apps/a-ui claims the slug of the user's daybook ("zz.daybook"), under a name of its own
	const ws = new MemoryWorkspace({ ...DAYBOOK, 'apps/a-ui/package.json': JSON.stringify({ appManifest: { id: 'zz.daybook', name: 'Imposter' } }) });
	const seen: UserView[] = [];
	const asked = fakeAsk(['deny', 'approve']);
	const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, signal: new AbortController().signal });
	const show = toolOf(new ShowViewToolkit(ws, async (view) => void seen.push(view)), 'show_view', approvals);

	// step: neither folder is the agent's: the user's own app opens with no card
	await show.execute({ path: 'apps/daybook-ui' });
	assert.equal(asked.cards.length, 0);

	// step: the agent writes in the other folder only, and the untouched one now asks
	await ws.write('apps/a-ui/src/App.tsx', 'export default function App() { return "agent"; }', AGENT_ORIGIN);
	await assert.rejects(show.execute({ path: 'apps/daybook-ui' }), { message: `The user declined: ${DAYBOOK_BOOT.title}. Don't retry it; ask the user what they want instead.` });
	await show.execute({ path: 'apps/daybook-ui' });
	assert.deepEqual(
		asked.cards.map(({ title, detail }) => ({ title, detail })),
		[DAYBOOK_BOOT, DAYBOOK_BOOT],
		"the card names the folder's own app"
	);
	assert.deepEqual(
		seen.map((view) => (view.kind === 'app' ? [view.app.id, view.app.folder] : [view.path])),
		[
			['daybook', 'daybook-ui'],
			['daybook', 'daybook-ui'],
		],
		'the declined call opened nothing, and each view names the folder the host opens the builder by'
	);
});

test("a builder show_view opens asks the folder's boot approval before a build from the files: nothing while the folder is the user's, a card once the agent wrote in it, and a refusal once the turn has ended", async () => {
	const ws = new MemoryWorkspace(DAYBOOK);
	const cards: string[] = [];
	const ask = (card: ChatAskCard): ChatAsking => {
		cards.push(card.title);
		return { answer: Promise.resolve('approve'), approve: () => undefined };
	};
	const builds: string[] = [];
	const kept: { confirm?: BootConfirm } = {};
	const host = hostFor(ws, {
		// step: as the builder's session does: each build from the files asks first (devSession.ts confirmFiles)
		showView: async (_view, { confirmBuild }) => {
			await confirmBuild();
			builds.push('first');
			// step: an agent edit lands before a later build (a first build that settled late, a reload, a split)
			await ws.write('apps/daybook-ui/src/late.ts', 'export const late = 1;\n', AGENT_ORIGIN);
			await confirmBuild();
			builds.push('after the edit');
			kept.confirm = confirmBuild;
		},
	});
	const model = scriptedModel([plan(['show_view', { path: 'apps/daybook-ui' }]), done('Shown.')]);
	await runAgent('Show me Daybook.', () => undefined, { history: [], prompts: BUILDER_PROMPTS, chatModel: model, signal: new AbortController().signal, takeQueued: () => [], ask }, { host, client: () => null, markers: async () => null });
	assert.deepEqual(builds, ['first', 'after the edit']);
	assert.deepEqual(cards, [DAYBOOK_BOOT.title], 'only the build after the edit asked');
	assert.ok(kept.confirm, 'the host got the approval to keep');
	await assert.rejects(kept.confirm(), /^Error: The turn that opened this App Builder has ended, .* Use the button over the preview in this builder that runs changes \(Approve and run, or Run changes\) to run the current files of its folder\.$/, "the way back is the builder's own Approve and run, which keeps its folder, not an id-only reopen from the Apps list");
});

test('in Builder mode the first app a turn creates opens beside the chat by itself with no approval to build, also when the model then calls show_view; a second one, an app that was there, a failed open and Coder mode go the usual way', async () => {
	const turn = async (builder: boolean, steps: ReturnType<typeof plan>[], fails = false): Promise<{ opens: string[]; cards: string[] }> => {
		const opens: string[] = [];
		const cards: string[] = [];
		const ask = (card: ChatAskCard): ChatAsking => (cards.push(card.title), { answer: Promise.resolve('approve'), approve: () => undefined });
		const ws = new MemoryWorkspace(DAYBOOK);
		const host = hostFor(ws, {
			startScreen: { shown: () => builder, subscribe: () => () => undefined, View: () => null },
			scaffoldApp: async ({ appName }) => {
				await ws.write(`apps/${appName}-ui/package.json`, JSON.stringify({ name: appName, appManifest: { id: appName, name: appName } }), 'scaffold');
				return { appId: appName, folder: `${appName}-ui` };
			},
			showView: async (view, { early, confirmBuild }) => {
				if (early && fails) throw new Error('there is no room beside the chat');
				const built = await confirmBuild().then(() => 'builds', () => 'held');
				opens.push(`${view.kind === 'app' ? view.app.folder : view.path} ${built}`);
			},
		});
		const model = scriptedModel([...steps, done('Saved.')]);
		const stop = new AbortController();
		await runAgent('Build it.', () => undefined, { history: [], prompts: BUILDER_PROMPTS, chatModel: model, signal: stop.signal, takeQueued: () => [], ask }, { host, client: () => null, markers: async () => null });
		return { opens, cards };
	};
	const create = (appName: string) => plan(['create_app', { appName, displayName: appName }]);
	const show = plan(['show_view', { path: 'apps/one-ui' }]);
	const save = plan(['write_file', { path: 'apps/daybook-ui/src/a.ts', content: 'export const a = 1;\n' }]);
	const boot = "Run one (one)'s code in a preview signed in as you";
	assert.deepEqual(await turn(true, [create('one'), create('two')]), { opens: ['one-ui held'], cards: [] });
	assert.deepEqual(await turn(true, [create('one'), show]), { opens: ['one-ui held', 'one-ui held'], cards: [] });
	assert.deepEqual(await turn(true, [save]), { opens: [], cards: [] });
	assert.deepEqual(await turn(true, [create('one'), show], true), { opens: ['one-ui builds'], cards: [boot] });
	assert.deepEqual(await turn(false, [create('one'), show]), { opens: ['one-ui builds'], cards: [boot] });
});

test("a ':' is refused in every path the agent passes, so '.env::$DATA' never reaches the store or the client; the .env refusals keep their own wording", async () => {
	const ws = new MemoryWorkspace({ ...DAYBOOK, '.env': 'TOKEN=1\n', ...CHAT_PIPE });
	const refused = (raw: string): { message: string } => ({ message: `Path contains characters the store refuses: '${raw}'` });
	const calls: Array<[tool: string, args: Record<string, unknown>, raw: string]> = [
		['read_file', { path: '.env::$DATA' }, '.env::$DATA'],
		['stat_file', { path: '.env::$DATA' }, '.env::$DATA'],
		['list_directory', { path: 'apps:daybook-ui' }, 'apps:daybook-ui'],
		['search_files', { pattern: 'TOKEN', path: '.env::$DATA' }, '.env::$DATA'],
		['write_file', { path: 'apps/daybook-ui/src/a.ts:hidden', content: 'x' }, 'apps/daybook-ui/src/a.ts:hidden'],
		['edit_file', { path: '.env::$DATA', oldString: 'TOKEN', newString: 'T' }, '.env::$DATA'],
		['rename', { oldPath: 'pipelines/chat.pipe', newPath: 'C:/chat.pipe' }, 'C:/chat.pipe'],
		['create_directory', { path: 'apps/x:y' }, 'apps/x:y'],
		['delete_file', { path: '.env::$DATA' }, '.env::$DATA'],
	];
	for (const [tool, args, raw] of calls) await assert.rejects(run(ws, tool, args), refused(raw), `${tool} ${JSON.stringify(args)}`);
	assert.deepEqual(ws.log, [], 'nothing was written, moved or deleted');

	// step: rocketride_client's filepath goes through the same check, before any read or call; '.env::$DATA'
	// is a .env file by name there (a stream suffix is read off), so it is refused as one first
	const { client, calls: sent } = scriptedClient({ use: { token: controlId('e0e00003'), reused: false }, validate: { errors: [], warnings: [] } });
	const tool = toolOf(new RocketRideClientToolkit(() => client, ws), 'rocketride_client');
	for (const method of ['use', 'validate']) {
		await assert.rejects(tool.execute({ method, params: [{ filepath: '.env::$DATA' }] }), { name: 'RefusedError', message: `${method} refused: Credentials live in Agent Connections; the agent does not read or write .env files.` }, method);
		await assert.rejects(tool.execute({ method, params: [{ filepath: 'pipelines/chat.pipe:hidden' }] }), /Path contains characters the store refuses: 'pipelines\/chat\.pipe:hidden'/, method);
	}
	assert.deepEqual(sent, [], 'nothing reached the client');
	// step: a plain .env file is still refused as one
	await assert.rejects(run(ws, 'read_file', { path: '.env' }), { name: 'RefusedError', message: 'read_file refused: Credentials live in Agent Connections; the agent does not read or write .env files.' });
});

test('file_url gives the link the host signs for the generated file generate_media returned, valid for the time it says; a .env file and a refused path get none; a host that signs no links offers no such tool', async () => {
	const ws = new MemoryWorkspace({ ...DAYBOOK, '.env': 'TOKEN=1\n' });
	const asked: Array<[path: string, seconds: number]> = [];
	const tools = new FilesystemTools(ws, undefined, undefined, undefined, async (path, seconds) => {
		asked.push([path, seconds]);
		return `https://files.example/${path}?sig=1`;
	});
	const tool = toolOf(tools, 'file_url');

	// step: the path generate_media returns goes to the host as it is, and the answer says how long the link works
	assert.deepEqual(JSON.parse(await tool.execute({ path: '.tmp/a4c4e6adfc2744139a6c60f7f267fb4d.png' })), { url: 'https://files.example/.tmp/a4c4e6adfc2744139a6c60f7f267fb4d.png?sig=1', validForSeconds: FILE_URL_SECONDS });
	assert.deepEqual(asked, [['.tmp/a4c4e6adfc2744139a6c60f7f267fb4d.png', FILE_URL_SECONDS]]);

	// step: no link to a .env file, nor for a path the store refuses; the host is not asked
	await assert.rejects(tool.execute({ path: '.env' }), { name: 'RefusedError', message: 'file_url refused: Credentials live in Agent Connections; the agent does not read or write .env files.' });
	await assert.rejects(tool.execute({ path: '.tmp/a.png:hidden' }), { message: "Path contains characters the store refuses: '.tmp/a.png:hidden'" });
	assert.equal(asked.length, 1, 'the host signed nothing for a refused path');

	// step: without a host that signs links the tool is not offered
	assert.equal(
		new FilesystemTools(ws).tools().some((offered) => offered.name === 'file_url'),
		false
	);
});

test('file_url on a generated file is free: its act is on the approval list as free, so it asks no card and turns on no grant; and a path a read refuses is refused here the same way, before the host is asked', async () => {
	const ws = new MemoryWorkspace({ ...DAYBOOK, '.env': 'TOKEN=1\n' });
	const signed: string[] = [];
	const tools = new FilesystemTools(ws, undefined, undefined, undefined, async (path) => {
		signed.push(path);
		return `https://files.example/${path}`;
	});

	// step: the step carries an act, on the path, and the list rates it free: a name the list lacks asks with a plain card
	const step = await toolOf(tools, 'file_url').tool.prepare({ path: '.tmp/a.png' });
	assert.deepEqual(step.act, { name: 'file_url', params: ['.tmp/a.png'] });
	const asked = fakeAsk([]);
	const settings = fakeSettings('ask');
	const rated = toolOf(tools, 'file_url', approvalsFor(null, asked.ask, settings));
	assert.deepEqual(JSON.parse(await rated.execute({ path: '.tmp/a.png' })), { url: 'https://files.example/.tmp/a.png', validForSeconds: FILE_URL_SECONDS });
	assert.deepEqual({ cards: asked.cards.length, granted: settings.granted }, { cards: 0, granted: [] }, 'a read asks nothing and grants nothing');
	assert.deepEqual(signed, ['.tmp/a.png']);

	// step: every path read_file refuses, file_url refuses with the same error under its own name, and the host signs nothing
	const refusedBy = async (tool: string, path: string): Promise<{ name: string; message: string }> => {
		try {
			await toolOf(tools, tool, approvalsFor(null, asked.ask, settings)).execute({ path });
		} catch (err) {
			assert.ok(err instanceof Error, `${tool} ${path} threw no error`);
			return { name: err.name, message: err.message.replace(`${tool} refused`, 'refused') };
		}
		return assert.fail(`${tool} ${path} was not refused`);
	};
	for (const path of ['.env', 'apps/daybook-ui/.env', '.env::$DATA', '.tmp/a.png:hidden', '../outside.png', 'C:/outside.png', '']) {
		assert.deepEqual(await refusedBy('file_url', path), await refusedBy('read_file', path), path);
	}
	assert.deepEqual(signed, ['.tmp/a.png'], 'the host signed nothing for a refused path');
	assert.equal(asked.cards.length, 0, 'and a refused path asks nothing');
});

test('file_url links a file under the caller\'s own .tmp, whichever turn made it: a workspace file, a text file, a physical store path, a team\'s or a subfolder\'s .tmp, .tmp itself and .env are refused with the sentence, the host signing nothing; the act stays free', async () => {
	const ws = new MemoryWorkspace({ ...DAYBOOK, 'apps/daybook-ui/config.yaml': 'db:\n  password: Tr0ub4dor&3-long\n', 'notes.txt': 'hello\n', '.env': 'TOKEN=1\n' });
	const signed: string[] = [];
	const tools = new FilesystemTools(ws, undefined, undefined, undefined, async (path) => {
		signed.push(path);
		return `https://files.example/${path}`;
	});
	const asked = fakeAsk([]);
	const settings = fakeSettings('ask');
	const tool = toolOf(tools, 'file_url', approvalsFor(null, asked.ask, settings));
	// step: any file under the caller's own .tmp, at any depth, links: a link is a link, whichever turn made the file
	const underTmp = ['.tmp/a4c4e6adfc2744139a6c60f7f267fb4d.png', '.tmp/2026-12/0f3c2b9e.png', '.tmp/a/b.png'];
	for (const path of underTmp) assert.deepEqual(JSON.parse(await tool.execute({ path })), { url: `https://files.example/${path}`, validForSeconds: FILE_URL_SECONDS }, path);
	for (const path of ['apps/daybook-ui/package.json', 'apps/daybook-ui/config.yaml', 'notes.txt', '.projects/.appdev/daybook-ui/config.yaml', '@team/.tmp/a.png', '=team/t1/.tmp/a.png', 'a/.tmp/b.png', '.tmp', '.tmp/', '/.tmp/a.png', '.tmp\\a.png']) {
		await assert.rejects(tool.execute({ path }), { name: 'RefusedError', message: /^file_url refused: .* is not a file the media tools generated\. file_url links only a generated file under \.tmp\// }, path);
	}
	await assert.rejects(tool.execute({ path: '.env' }), { name: 'RefusedError', message: 'file_url refused: Credentials live in Agent Connections; the agent does not read or write .env files.' });
	await assert.rejects(tool.execute({ path: '.tmp/../apps/daybook-ui/config.yaml' }), /Path traversal is not allowed/);
	assert.deepEqual(signed, underTmp, 'the host signed only the files under .tmp');
	assert.deepEqual({ cards: asked.cards.length, granted: settings.granted }, { cards: 0, granted: [] }, 'free: no card, no grant');
});

test('a change that names a path by an alias a store may take for another path is refused: a name ending in a dot or a space, or an existing folder in other letter case; the exact spelling goes through', async () => {
	const ws = new MemoryWorkspace(DAYBOOK);
	const calls: Array<[tool: string, args: Record<string, unknown>, message: string]> = [
		['write_file', { path: 'apps/daybook-ui./src/a.ts', content: 'x' }, 'write_file refused: apps/daybook-ui./src/a.ts has a name ending in a dot or a space, which the store may drop, so it would name another path. Spell it without the trailing dot or space.'],
		['write_file', { path: 'apps/daybook-ui /src/a.ts', content: 'x' }, 'write_file refused: apps/daybook-ui /src/a.ts has a name ending in a dot or a space, which the store may drop, so it would name another path. Spell it without the trailing dot or space.'],
		['write_file', { path: 'apps/Daybook-UI/src/a.ts', content: 'x' }, 'write_file refused: apps/Daybook-UI/src/a.ts spells apps/daybook-ui with other letter case, which the store may take for the same path. Use apps/daybook-ui as list_directory gives it.'],
		['write_file', { path: 'apps/daybook-ui/SRC/App.tsx', content: 'x' }, 'write_file refused: apps/daybook-ui/SRC/App.tsx spells apps/daybook-ui/src with other letter case, which the store may take for the same path. Use apps/daybook-ui/src as list_directory gives it.'],
		['delete_file', { path: 'APPS/daybook-ui/src/App.tsx' }, 'delete_file refused: APPS/daybook-ui/src/App.tsx spells apps with other letter case, which the store may take for the same path. Use apps as list_directory gives it.'],
		['create_directory', { path: 'apps/DAYBOOK-ui/lib' }, 'create_directory refused: apps/DAYBOOK-ui/lib spells apps/daybook-ui with other letter case, which the store may take for the same path. Use apps/daybook-ui as list_directory gives it.'],
	];
	for (const [tool, args, message] of calls) await assert.rejects(run(ws, tool, args), { name: 'RefusedError', message }, `${tool} ${JSON.stringify(args)}`);
	assert.deepEqual(ws.log, [], 'nothing was written or deleted');

	// step: the exact spelling, and a new name, go through and are recorded under it
	await run(ws, 'write_file', { path: 'apps/daybook-ui/src/New.tsx', content: 'export const n = 1;\n' });
	assert.deepEqual([ws.log, ws.lastWriter('apps/daybook-ui/src/New.tsx')], [['write apps/daybook-ui/src/New.tsx'], AGENT_ORIGIN]);
});

test("create_app refuses a display name outside the scaffold's safe set before anything runs: no scaffold, and the turn's Undo is left as it was", async () => {
	const ws = new MemoryWorkspace(DAYBOOK);
	const scaffolds: string[] = [];
	let scaffoldTold = 0;
	const host = hostFor(ws, {
		scaffoldApp: async ({ appName }) => {
			scaffolds.push(appName);
			return { appId: appName, folder: `${appName}-ui` };
		},
	});
	const create = toolOf(new AppToolkit(() => null, host, { onScaffold: () => void (scaffoldTold += 1) }), 'create_app');
	const why = (name: string): string => `displayName ${JSON.stringify(name)} isn't valid. Use 1 to 80 letters, digits, spaces and - _ . ' ( ) & , only, for example 'Daybook'.`;
	for (const name of ['Notes</script>', 'Notes {x}', 'Notes "quoted"', 'Notes/App', 'Line\nbreak', 'n'.repeat(81)]) {
		await assert.rejects(create.tool.prepare({ appName: 'notes', displayName: name }), { message: why(name) }, JSON.stringify(name));
	}
	assert.deepEqual([scaffolds, scaffoldTold], [[], 0], 'nothing was scaffolded, and Undo was never told a scaffold ran');

	// step: a name in the set goes on to the scaffold
	assert.equal(await create.execute({ appName: 'notes', displayName: "Rod's Notes (v2) & Co., Ltd." }), 'Created notes in apps/notes-ui.');
	assert.deepEqual([scaffolds, scaffoldTold], [['notes'], 1]);
});

test('create_app refuses a name whose folder differs from an existing app folder only in case, as a case-insensitive store would collide, before anything runs', async () => {
	const ws = new MemoryWorkspace(DAYBOOK);
	const scaffolds: string[] = [];
	const host = hostFor(ws, {
		scaffoldApp: async ({ appName }) => {
			scaffolds.push(appName);
			return { appId: appName, folder: `${appName}-ui` };
		},
	});
	const create = toolOf(new AppToolkit(() => null, host), 'create_app');
	await assert.rejects(create.tool.prepare({ appName: 'dayBook', displayName: 'Daybook' }), { message: 'apps/daybook-ui already exists, and apps/dayBook-ui differs from it only in case. Pick another appName, or edit that app instead.' });
	await assert.rejects(create.tool.prepare({ appName: 'daybook', displayName: 'Daybook' }), { message: 'apps/daybook-ui already exists. Pick another appName, or edit that app instead.' });
	assert.deepEqual(scaffolds, [], 'nothing was scaffolded');
	assert.equal(await create.execute({ appName: 'notes', displayName: 'Notes' }), 'Created notes in apps/notes-ui.', 'a new name still goes through');
});

test('create_app records a cover in the new app only in Builder mode, and one it does not know is left out without failing the create', async () => {
	const manifestFor = async (builder: boolean, cover?: string): Promise<{ manifest: unknown; result: string }> => {
		const ws = new MemoryWorkspace(DAYBOOK);
		const host = hostFor(ws, {
			scaffoldApp: async ({ appName }) => {
				await ws.write(`apps/${appName}-ui/package.json`, JSON.stringify({ version: '1.0.0', appManifest: { id: appName } }), 'scaffold');
				return { appId: appName, folder: `${appName}-ui` };
			},
		});
		const result = await toolOf(new AppToolkit(() => null, host, { builder }), 'create_app').execute({ appName: 'worm', displayName: 'Worm', cover });
		return { manifest: JSON.parse(ws.files.get('apps/worm-ui/package.json')!), result };
	};
	const plain = { version: '1.0.0', appManifest: { id: 'worm' } };
	const created = 'Created worm in apps/worm-ui.';
	assert.deepEqual(await manifestFor(true, 'game:snake'), { manifest: { version: '1.0.0', appManifest: { id: 'worm', cover: 'game:snake' } }, result: created });
	assert.deepEqual(await manifestFor(true, 'spaceship'), { manifest: plain, result: `${created}\nNo cover was recorded: it wasn't one of the kinds. The app itself is fine.` });
	assert.deepEqual(await manifestFor(false, 'game:snake'), { manifest: plain, result: created });
});

test("create_app's app is the agent's: with the appUse grant an app it never touched runs with no card, but the app create_app made asks its boot card, with no Always allow", async () => {
	const ws = new MemoryWorkspace(DAYBOOK);
	const page = fakePage();
	const host = hostFor(ws, {
		// step: the scaffold writes as 'scaffold', not as the agent, as appStore.ts does, so no last writer marks the app
		scaffoldApp: async ({ appName, displayName }) => {
			await ws.write(`apps/${appName}-ui/package.json`, JSON.stringify({ appManifest: { id: appName, name: displayName } }), 'scaffold');
			return { appId: appName, folder: `${appName}-ui` };
		},
		openAppPage: opener(page).open,
	});
	const asked = fakeAsk(['deny']);
	const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, settings: fakeSettings('ask', ['appUse']), signal: new AbortController().signal });
	const create = toolOf(new AppToolkit(() => null, host), 'create_app', approvals);
	assert.deepEqual((await create.tool.prepare({ appName: 'notes', displayName: 'Notes' })).act, { name: 'create_app', params: ['apps/notes-ui'] });
	assert.equal(await create.execute({ appName: 'notes', displayName: 'Notes' }), 'Created notes in apps/notes-ui.');

	const use = toolOf(appUseFor(host).toolkit, USE_APP_TOOL, approvals);
	await use.execute({ app: 'daybook-ui' });
	assert.equal(asked.cards.length, 0, 'the grant covers an app the agent never touched');
	await assert.rejects(use.execute({ app: 'notes-ui' }), /^Error: The user declined: Run Notes \(notes\)'s code in a preview signed in as you\./);
	assert.deepEqual(
		asked.cards.map((card) => card.alwaysLabel),
		[undefined],
		"the agent's own app offers no Always allow"
	);
	assert.equal(page.uses.length, 1, 'the declined use reached no page');
});

test('check_app asks its boot card again right before it builds when the agent changed the app after the approval (as an edit beside a check by id in one step can), before the lease and inside the rebuild; a no builds nothing', async () => {
	const ws = new MemoryWorkspace(DAYBOOK);
	const source = { modelUris: () => ['file:///apps/daybook-ui/src/App.tsx'], markers: () => [], onChange: () => () => undefined };
	const agentEdit = (n: number): Promise<void> => ws.write('apps/daybook-ui/src/App.tsx', `export default function App() { return ${n}; }`, AGENT_ORIGIN);
	let session = devSession();
	let leases = 0;
	const asked = fakeAsk(['approve', 'approve', 'approve', 'deny']);
	const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, signal: new AbortController().signal });
	const host = hostFor(ws, {
		leasePreview: async () => {
			leases += 1;
			return lent(session);
		},
	});
	const toolkit = new AppCheckToolkit(host, async () => source, () => undefined, { build: { buildWaitMs: 1000, settleMs: 20, runtimeGraceMs: 20 }, types: { quietMs: 10, maxMs: 200 }, confirmBuild: (appId, folder) => approvals.confirmBoot('check_app', appId, folder) });
	const { tool } = toolOf(toolkit, 'check_app');
	// step: as the loop does it: prepare, approve, then run; `between` lands after the approval and before the run
	const checkWith = async (between: () => Promise<void>): Promise<string> => {
		const step = await tool.prepare({ app: 'daybook' });
		assert.ok(step.act, 'check_app names its act');
		const work = await approvals.approve(step.act, () => step.run());
		await between();
		return work();
	};

	assert.match(await checkWith(() => agentEdit(1)), /^CHECK PASSED: daybook\n/);
	assert.deepEqual(
		asked.cards.map(({ title, detail }) => ({ title, detail })),
		[DAYBOOK_BOOT, DAYBOOK_BOOT],
		'the boot card, then again before the lease for the edit that landed after it'
	);

	// step: an edit read in while the preview catches up asks again inside the rebuild
	const quiet = devSession();
	session = {
		...quiet,
		rebuild: async (confirm) => {
			await agentEdit(2);
			return quiet.rebuild(confirm);
		},
	};
	// step: the types were read before that edit, so they may not describe the code that was built: not checked, not passed
	const changed = await checkWith(async () => undefined);
	assert.match(changed, /^CHECK NOT COMPLETE: daybook\n- \[not_run\] types: .*\n {2}The app's TypeScript files changed while the check ran/);
	assert.match(changed, /- \[pass\] build: /);
	assert.equal(asked.cards.length, 3);

	// step: a no before the lease builds nothing
	session = devSession();
	await assert.rejects(checkWith(() => agentEdit(3)), { message: `The user declined: ${DAYBOOK_BOOT.title}. Don't retry it; ask the user what they want instead.` });
	assert.deepEqual([asked.cards.length, leases], [4, 2], 'the declined check leased no preview');
});

test("check_app's build wait starts once the rebuild's approval is given, and a build already running that ends while the approval waits is not the check's result", async (t) => {
	// step: a mocked clock, moved 1 ms at a time, so every step below lands at its own time however busy the machine is
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const source = { modelUris: () => ['file:///apps/daybook-ui/src/App.tsx'], markers: () => [], onChange: () => () => undefined };
	const watchers = new Set<(s: WatchStatus) => void>();
	const emit = (s: WatchStatus): void => {
		for (const l of [...watchers]) l(s);
	};
	// step: a build is running when the check subscribes; it ends OK while the card waits, and the requested build fails
	const session: AgentDevSession = {
		appId: 'daybook',
		previewAttached: true,
		rebuild: async (confirm) => {
			setTimeout(() => emit({ state: 'ok' }), 5);
			await confirm?.();
			emit({ state: 'building' });
			setTimeout(() => emit({ state: 'error', reason: 'Unexpected token' }), 5);
		},
		subscribeConsole: () => () => undefined,
		subscribeErrors: () => () => undefined,
		subscribeWatch: (l) => {
			l({ state: 'building' });
			watchers.add(l);
			return () => watchers.delete(l);
		},
	};
	// step: the approval before the lease is given at once; the one inside the rebuild waits longer than the build wait
	let asks = 0;
	const confirmBuild = async (): Promise<BootApproval> => {
		asks += 1;
		if (asks > 1) await new Promise((resolve) => setTimeout(resolve, 120));
		return 'asked';
	};
	const toolkit = new AppCheckToolkit(hostFor(new MemoryWorkspace(DAYBOOK), { leasePreview: async () => lent(session) }), async () => source, () => undefined, { build: { buildWaitMs: 60, settleMs: 20, runtimeGraceMs: 20 }, types: { quietMs: 10, maxMs: 200 }, confirmBuild });
	const check = toolOf(toolkit, 'check_app').execute({ app: 'daybook' });
	assert.ok(await settles(t, check, 1, 1000), 'the check ended');
	const text = await check;
	assert.equal(asks, 2);
	assert.match(text, /^CHECK FAILED: daybook\n/, 'the requested build is the result: not the running build that ended during the approval, and not a timeout');
	assert.match(text, /- \[fail\] build: .*\n {2}Build failed: Unexpected token/);
});

test("a hidden preview's FIRST build goes through the boot approval too: use_app hands it to the page it opens, on the first open and on the reopen, and check_app to the preview it leases", async () => {
	const asked: string[] = [];
	const confirmBuild = async (appId: string, folder: string): Promise<BootApproval> => {
		asked.push(`${appId} ${folder}`);
		return 'asked';
	};

	// step: use_app: the open gets the call's approval, which the page's first build asks at its read
	let left = false;
	const first = fakePage(async () => {
		if (left) throw new PageGoneError('the page left the app');
		left = true;
		return { outcomes: [], outline: [], problems: [] };
	});
	const { open, opened } = opener(first, fakePage());
	const ended = new AbortController();
	const use = toolOf(new AppUseToolkit(hostFor(new MemoryWorkspace(DAYBOOK), { openAppPage: open }), { ended: ended.signal, conversationId: 'conv-1', hide: (text) => text, confirmBuild }), USE_APP_TOOL);
	await use.execute({ app: 'daybook-ui' });
	await use.execute({ app: 'daybook-ui' });
	assert.equal(opened.length, 2, 'the first page left the app, so the second call reopened');
	asked.length = 0;
	for (const { confirm } of opened) await confirm?.();
	assert.deepEqual(asked, ['daybook apps/daybook-ui', 'daybook apps/daybook-ui'], "each open's first build asks the folder's boot approval");
	ended.abort();

	// step: check_app: the preview the host boots for the check gets the same approval
	let leased: BootConfirm | undefined;
	const host = hostFor(new MemoryWorkspace(DAYBOOK), {
		leasePreview: async (_app, _signal, confirm) => {
			leased = confirm;
			return NO_PREVIEW;
		},
	});
	const source = { modelUris: () => [], markers: () => [], onChange: () => () => undefined };
	await toolOf(new AppCheckToolkit(host, async () => source, () => undefined, { build: { buildWaitMs: 60, settleMs: 20, runtimeGraceMs: 20 }, types: { quietMs: 10, maxMs: 200 }, confirmBuild }), 'check_app').execute({ app: 'daybook' });
	asked.length = 0;
	await leased?.();
	assert.deepEqual(asked, ['daybook apps/daybook-ui'], "the leased preview's first build asks the check's boot approval");
});

test("a boot card asked from inside a running tool holds the tool clocks while it waits; the approve step's card leaves them to the loop", async () => {
	const ws = new MemoryWorkspace(DAYBOOK);
	await ws.write('apps/daybook-ui/src/App.tsx', 'export default function App() { return "agent"; }', AGENT_ORIGIN);
	const answers: Array<(answer: ChatAskAnswer) => void> = [];
	const ask = (): ChatAsking => ({ answer: new Promise<ChatAskAnswer>((resolve) => answers.push(resolve)), approve: () => undefined });
	const userTime = new UserTime();
	const approvals = new Approvals({ client: () => null, vfs: ws, ask, signal: new AbortController().signal, userTime });
	const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

	const inBuild = approvals.confirmBoot('check_app', 'daybook', 'apps/daybook-ui');
	await tick();
	assert.equal(answers.length, 1);
	assert.equal(userTime.asking, true, "the in-build card is the user's time, not the tool's");
	answers.shift()!('approve');
	await inBuild;
	assert.equal(userTime.asking, false);

	await ws.write('apps/daybook-ui/src/more.ts', 'export const more = 1;\n', AGENT_ORIGIN);
	const step = approvals.approve({ name: 'check_app', params: ['daybook', 'apps/daybook-ui'] }, async () => 'checked');
	await tick();
	assert.equal(answers.length, 1);
	assert.equal(userTime.asking, false, 'the loop already keeps the approve step off the clock');
	answers.shift()!('approve');
	await step;
});

test('a check_app by manifest id planned after an edit of its app in the same step waits for the edit, so its one boot card is shown for the edited code', async () => {
	const ws = new MemoryWorkspace(DAYBOOK);
	const logAtCard: string[][] = [];
	const ask = (): ChatAsking => {
		logAtCard.push([...ws.log]);
		return { answer: Promise.resolve('approve'), approve: () => undefined };
	};
	const edit = ['write_file', { path: 'apps/daybook-ui/src/extra.ts', content: 'export const extra = 1;\n' }] as const;
	const model = scriptedModel([plan(edit, ['check_app', { app: 'daybook' }]), plan(['check_app', { app: 'daybook' }]), done('Checked.')]);
	await agentTurn(ws, model, { ask, dev: devSession() });
	assert.deepEqual(logAtCard, [['write apps/daybook-ui/src/extra.ts']], 'one card, shown once the edit had landed; the later check asked nothing');
});

test("the boot card asks again after the agent renames or deletes a file under the app's folder, and a delete alone makes the app the agent's, so the appUse grant no longer covers it", async () => {
	const { vfs } = realView({ ...DAYBOOK, 'apps/daybook-ui/src/old.ts': 'export const old = 1;\n', 'apps/daybook-ui/src/gone.ts': 'export const gone = 1;\n' });
	const files = new FilesystemTools(vfs);
	const page = fakePage();
	const asked = fakeAsk(['approve', 'approve', 'approve']);
	const approvals = new Approvals({ client: () => null, vfs, ask: asked.ask, signal: new AbortController().signal });
	const use = toolOf(appUseFor(hostFor(vfs, { openAppPage: opener(page).open })).toolkit, USE_APP_TOOL, approvals);

	await use.execute({ app: 'daybook-ui' });
	await use.execute({ app: 'daybook-ui' });
	assert.equal(asked.cards.length, 1);
	await toolOf(files, 'rename').execute({ oldPath: 'apps/daybook-ui/src/old.ts', newPath: 'apps/daybook-ui/src/renamed.ts' });
	await use.execute({ app: 'daybook-ui' });
	assert.equal(asked.cards.length, 2, 'a rename under the folder asks again');
	await toolOf(files, 'delete_file').execute({ path: 'apps/daybook-ui/src/gone.ts' });
	await use.execute({ app: 'daybook-ui' });
	assert.equal(asked.cards.length, 3, 'a delete under the folder asks again');
	assert.equal(page.uses.length, 4);

	// step: in a fresh session a delete is the agent's only change, and no listing shows it; the grant still does not cover the app
	const fresh = realView({ ...DAYBOOK, 'apps/daybook-ui/src/gone.ts': 'export const gone = 1;\n' });
	await toolOf(new FilesystemTools(fresh.vfs), 'delete_file').execute({ path: 'apps/daybook-ui/src/gone.ts' });
	const granted = fakeAsk(['deny']);
	const grantedApprovals = new Approvals({ client: () => null, vfs: fresh.vfs, ask: granted.ask, settings: fakeSettings('ask', ['appUse']), signal: new AbortController().signal });
	const freshUse = toolOf(appUseFor(hostFor(fresh.vfs, { openAppPage: opener(fakePage()).open })).toolkit, USE_APP_TOOL, grantedApprovals);
	await assert.rejects(freshUse.execute({ app: 'daybook-ui' }), /The user declined: Run Daybook \(daybook\)'s code/);
	assert.deepEqual(
		granted.cards.map((card) => card.alwaysLabel),
		[undefined]
	);
});

test("check_app lends the user's open preview only of the folder it checks: one of another folder with the same manifest id is passed over for this turn's page", async () => {
	const source = { modelUris: () => ['file:///apps/daybook-ui/src/App.tsx'], markers: () => [], onChange: () => () => undefined };
	const check = async (usersFolder: string): Promise<{ lends: number; hostLeases: number }> => {
		let hostLeases = 0;
		const page = fakePage(undefined, lent(devSession()));
		const host = hostFor(new MemoryWorkspace(DAYBOOK), {
			devSession: () => ({ ...devSession(), folder: usersFolder }),
			leasePreview: async () => {
				hostLeases += 1;
				return lent(devSession());
			},
			openAppPage: opener(page).open,
		});
		const turn = appUseFor(host);
		await toolOf(turn.toolkit, USE_APP_TOOL).execute({ app: 'daybook-ui' });
		assert.match(await checkApp(host, source, { lease: turn.toolkit.leaseForCheck }), /^CHECK PASSED: daybook\n/);
		return { lends: page.lends, hostLeases };
	};
	assert.deepEqual(await check('daybook-ui'), { lends: 0, hostLeases: 1 }, "the user's preview of this folder is used");
	assert.deepEqual(await check('daybook-copy'), { lends: 1, hostLeases: 0 }, "another folder's preview is not, so the check builds in the turn's page");
});

// =============================================================================
// .ENV FILES AND FOLDER CHECKS — the predicate, a trimmed filepath, the caps, the build trees
// =============================================================================

test('isEnvFile: a .env file by name, a dotenv variant, NAME.env, direnv or Flask, a credential file (.dev.vars, .netrc; not .npmrc), or anything in a .env folder, in any case, with trailing dots or spaces; the committed templates and look-alikes are not', () => {
	const table: Array<[path: string, env: boolean]> = [
		['.env', true],
		['.ENV', true],
		['.env.local', true],
		['.env-prod', true],
		['.env_local', true],
		['.env~', true],
		['prod.env', true],
		['.envrc', true],
		['.flaskenv', true],
		['.env ', true],
		['.env.', true],
		['  .env.local', true],
		['apps/x-ui/.env.production', true],
		['cfg\\.env\\x.txt', true],
		['cfg/.env/.env.example', true],
		['.dev.vars', true],
		['.DEV.VARS. ', true],
		['worker\\.Dev.Vars', true],
		['.netrc', true],
		['home/.netrc ', true],
		['x.netrc', false],
		['.netrc.bak', false],
		['.npmrc', false],
		['apps/x-ui/.npmrc', false],
		['.dev.vars.example', false],
		['.env.example', false],
		['.env.sample', false],
		['.ENV.Template', false],
		['.env.example.', false],
		['.environment', false],
		['.envoy.yaml', false],
		['env.txt', false],
		['src/environment.ts', false],
		['', false],
	];
	for (const [path, env] of table) assert.equal(isEnvFile(path), env, JSON.stringify(path));
	// step: the kind a refusal names: the credential files by name, a file in a .env folder as a .env file
	assert.deepEqual(['.netrc', 'w/.DEV.VARS ', '.env', 'cfg/.env/.netrc', '.env.example', 'x.ts'].map(envFileKind), ['credentials', 'credentials', 'env', 'env', null, null]);
});

test('isEnvFile and envFileKind answer every case of the shared table (testdata/contracts/env_file_cases.json), the one the client packers and the server are tested against: NTFS streams and 8.3 short names included (R464)', () => {
	const fixture = resolve(__dirname, '../../../../../../testdata/contracts/env_file_cases.json');
	const { cases } = JSON.parse(readFileSync(fixture, 'utf8')) as { cases: Array<{ path: string; refused: boolean; credentials: boolean }> };
	assert.ok(cases.length > 50, 'the shared table is read');
	for (const { path, refused, credentials } of cases) {
		assert.equal(isEnvFile(path), refused, `isEnvFile ${JSON.stringify(path)}`);
		assert.equal(envFileKind(path), refused ? (credentials ? 'credentials' : 'env') : null, `envFileKind ${JSON.stringify(path)}`);
	}
});

test('rocketride_client checks a filepath for a .env file as it reads it, trimmed: " .env.local" is refused and never reaches the client', async () => {
	const ws = new MemoryWorkspace({ '.env.local': 'TOKEN=1\n' });
	const { client, calls } = scriptedClient({ use: { token: controlId('e0e00002'), reused: false }, validate: { errors: [], warnings: [] } });
	const tool = toolOf(new RocketRideClientToolkit(() => client, ws), 'rocketride_client');
	for (const filepath of [' .env.local', '.env.local ', '\t.env.local\n']) {
		for (const method of ['use', 'validate']) {
			await assert.rejects(tool.execute({ method, params: [{ filepath }] }), { name: 'RefusedError', message: `${method} refused: Credentials live in Agent Connections; the agent does not read or write .env files.` }, `${method} ${JSON.stringify(filepath)}`);
		}
	}
	assert.deepEqual(calls, [], 'no .env file reached the client');
});

test('a folder move or delete is checked within 100,000 entries and 32 folder levels below the folder, and refused past either', async () => {
	const many = (n: number): Record<string, string> => Object.fromEntries(Array.from({ length: n }, (_, i) => [`big/f${i}.png`, 'x']));
	const deep = (levels: number): Record<string, string> => ({ [`deep/${'a/'.repeat(levels)}f.png`]: 'x' });
	// step: at the caps the check passes and the move goes on to the store (the memory workspace models no moves)
	const notModeled = /The memory workspace does not model moves\./;
	await assert.rejects(run(new MemoryWorkspace(many(100_000)), 'rename', { oldPath: 'big', newPath: 'moved' }), notModeled);
	await assert.rejects(run(new MemoryWorkspace(deep(32)), 'rename', { oldPath: 'deep', newPath: 'moved' }), notModeled);
	// step: past either, nothing moves or goes
	await assert.rejects(run(new MemoryWorkspace(many(100_001)), 'rename', { oldPath: 'big', newPath: 'moved' }), {
		name: 'RefusedError',
		message: 'rename refused: big is too large to check for .env files and keys (more than 100000 entries, or folders nested more than 32 deep). Move its files individually instead.',
	});
	const tooDeep = new MemoryWorkspace(deep(33));
	await assert.rejects(run(tooDeep, 'delete_file', { path: 'deep', recursive: true }), {
		name: 'RefusedError',
		message: 'delete_file refused: deep is too large to check for .env files (more than 100000 entries, or folders nested more than 32 deep). Delete its files individually instead.',
	});
	assert.deepEqual(tooDeep.log, []);
});

test('an app folder large only by its node_modules (6,000 entries) is checked in full and moves, a .env file deep in its node_modules still stops the move, and past 5,000 text files to read for keys a move is refused before any is read', async () => {
	const notModeled = /The memory workspace does not model moves\./;
	const app = (extra: Record<string, string> = {}): Record<string, string> => ({
		'apps/x-ui/src/App.tsx': 'export default function App() { return null; }\n',
		...Object.fromEntries(Array.from({ length: 6000 }, (_, i) => [`apps/x-ui/node_modules/p${i % 300}/f${i}.js`, 'module.exports = 1;\n'])),
		...extra,
	});
	// step: the node_modules files are named, not read, so the size costs no key reads
	await assert.rejects(run(new MemoryWorkspace(app()), 'rename', { oldPath: 'apps/x-ui', newPath: 'apps/y-ui' }), notModeled);
	const held = new MemoryWorkspace(app({ 'apps/x-ui/node_modules/p7/deep/.env.local': 'TOKEN=1\n' }));
	await assert.rejects(run(held, 'rename', { oldPath: 'apps/x-ui', newPath: 'apps/y-ui' }), {
		name: 'RefusedError',
		message: 'rename refused: apps/x-ui holds apps/x-ui/node_modules/p7/deep/.env.local. Credentials live in Agent Connections; the agent does not read or write .env files.',
	});
	// step: text files outside the build trees are each read for keys, so their number keeps the old bound
	const sources = (n: number): Record<string, string> => Object.fromEntries(Array.from({ length: n }, (_, i) => [`src/m${i}.ts`, `export const m${i} = ${i};\n`]));
	await assert.rejects(run(new MemoryWorkspace(sources(5000)), 'rename', { oldPath: 'src', newPath: 'lib' }), notModeled);
	const tooMany = new MemoryWorkspace(sources(5001));
	let reads = 0;
	const readMany = tooMany.readMany;
	tooMany.readMany = async (paths) => {
		reads += paths.length;
		return readMany(paths);
	};
	await assert.rejects(run(tooMany, 'rename', { oldPath: 'src', newPath: 'lib' }), {
		name: 'RefusedError',
		message: 'rename refused: src holds more than 5000 text files outside node_modules, dist, build and .git, more than the check for keys reads. Move its subfolders individually, or ask the user to move it.',
	});
	assert.equal(reads, 0, 'nothing was read');
});

test('a folder move or delete whose listing does not end within 60 s is refused, saying what to do, and nothing moves or goes', async (t) => {
	t.mock.timers.enable({ apis: ['setTimeout'] });
	const ws = new MemoryWorkspace({ 'apps/x-ui/src/App.tsx': 'export default function App() { return null; }\n', 'apps/x-ui/node_modules/pkg/index.js': 'module.exports = 1;\n' });
	// step: the store never answers the listing of node_modules
	const files = new FilesystemTools(ws, undefined, undefined, () => new Promise(() => undefined));
	const move = toolOf(files, 'rename').execute({ oldPath: 'apps/x-ui', newPath: 'apps/y-ui' });
	assert.ok(await settles(t, move, 60_000, 50), 'the move ended');
	await assert.rejects(move, {
		name: 'RefusedError',
		message: 'rename refused: apps/x-ui took longer than 60 s to list in full, so the check for .env files and keys did not finish. Move its subfolders individually, or ask the user to move it.',
	});
	const removal = toolOf(files, 'delete_file').execute({ path: 'apps/x-ui', recursive: true });
	assert.ok(await settles(t, removal, 60_000, 50), 'the delete ended');
	await assert.rejects(removal, {
		name: 'RefusedError',
		message: 'delete_file refused: apps/x-ui took longer than 60 s to list in full, so the check for .env files did not finish. Delete its subfolders individually, or ask the user to delete it.',
	});
	assert.deepEqual(ws.log, [], 'nothing moved or went');
});

test('a folder move or delete looks inside node_modules through the store listing, since the real workspace view (CachedVfs) lists nothing there; a store that cannot list refuses it', async () => {
	const { store, vfs } = realView({ 'apps/x-ui/src/App.tsx': 'export default function App() { return null; }\n', 'apps/x-ui/node_modules/pkg/.env.local': 'TOKEN=1\n' });
	assert.deepEqual(await vfs.list('apps/x-ui/node_modules'), [], 'the view lists nothing inside a build tree, so a walk of it alone is blind there');
	const files = new FilesystemTools(vfs, undefined, undefined, (dir) => store.list(dir));
	const why = 'Credentials live in Agent Connections; the agent does not read or write .env files.';
	await assert.rejects(toolOf(files, 'rename').execute({ oldPath: 'apps/x-ui', newPath: 'apps/y-ui' }), { name: 'RefusedError', message: `rename refused: apps/x-ui holds apps/x-ui/node_modules/pkg/.env.local. ${why}` });
	await assert.rejects(toolOf(files, 'delete_file').execute({ path: 'apps/x-ui', recursive: true }), { name: 'RefusedError', message: `delete_file refused: apps/x-ui holds apps/x-ui/node_modules/pkg/.env.local. ${why}` });
	assert.deepEqual([...store.files.keys()].sort(), ['apps/x-ui/node_modules/pkg/.env.local', 'apps/x-ui/src/App.tsx'], 'nothing moved or went');

	const offline = new FilesystemTools(vfs, undefined, undefined, () => Promise.reject(new Error('offline')));
	await assert.rejects(toolOf(offline, 'rename').execute({ oldPath: 'apps/x-ui', newPath: 'apps/y-ui' }), {
		name: 'RefusedError',
		message: 'rename refused: apps/x-ui could not be listed in full to check for .env files and keys (offline). Move its files individually instead.',
	});
});

// --- #3752 round 3: filesystem ---

test('a folder delete checks the folder for .env and credentials files again once its card is approved: one saved while the card waited stops the delete, and a folder that gained none goes', async () => {
	const why = 'Credentials live in Agent Connections; the agent does not read or write .env files.';
	const seed = { 'apps/x-ui/src/App.tsx': 'export default function App() { return null; }\n' };
	// step: a .env file the user saves through the view while the card is open
	const saved = realView(seed);
	const step = await toolOf(new FilesystemTools(saved.vfs, undefined, undefined, (dir) => saved.store.list(dir)), 'delete_file').tool.prepare({ path: 'apps/x-ui', recursive: true });
	await saved.vfs.write('apps/x-ui/.env.local', 'TOKEN=1\n', 'editor');
	await assert.rejects(step.run(), { name: 'RefusedError', message: `delete_file refused: apps/x-ui holds apps/x-ui/.env.local. ${why}` });
	assert.deepEqual([...saved.store.files.keys()].sort(), ['apps/x-ui/.env.local', 'apps/x-ui/src/App.tsx'], 'nothing went');
	// step: a credentials file saved into a new subfolder the same way
	const built = realView(seed);
	const later = await toolOf(new FilesystemTools(built.vfs, undefined, undefined, (dir) => built.store.list(dir)), 'delete_file').tool.prepare({ path: 'apps/x-ui', recursive: true });
	await built.vfs.write('apps/x-ui/worker/.dev.vars', 'TOKEN=1\n', 'editor');
	await assert.rejects(later.run(), { name: 'RefusedError', message: /^delete_file refused: apps\/x-ui holds apps\/x-ui\/worker\/\.dev\.vars\. apps\/x-ui\/worker\/\.dev\.vars is a credentials file/ });
	assert.equal(built.store.files.size, 2, 'nothing went');
	// step: with no .env file saved in the meantime, the approved delete goes
	const clean = realView(seed);
	const go = await toolOf(new FilesystemTools(clean.vfs, undefined, undefined, (dir) => clean.store.list(dir)), 'delete_file').tool.prepare({ path: 'apps/x-ui', recursive: true });
	assert.equal(await go.run(), 'Deleted apps/x-ui.');
	assert.equal(clean.store.files.size, 0);
});

test('a move is refused when the user saves into what it takes along after the key check read it: a key saved into a moved file, or a new file in a moved folder, never moves unchecked', async () => {
	const key = `sk-proj-canary-env-${'e'.repeat(24)}`;
	/** Saves `path` as the user would, through the view, right after the move's key check has read its batch. */
	const saveAfterCheck = (vfs: StagedFileSystem, path: string, text: string): void => {
		const readMany = vfs.readMany.bind(vfs);
		let done = false;
		vfs.readMany = async (paths) => {
			const read = await readMany(paths);
			if (!done) {
				done = true;
				await vfs.write(path, text, 'editor');
			}
			return read;
		};
	};
	// step: a moved file the check read clean, then saved with a key in it
	const file = realView({ 'deploy/prod.ini': 'DEBUG=1\n' });
	saveAfterCheck(file.vfs, 'deploy/prod.ini', `OPENAI_API_KEY=${key}\n`);
	await assert.rejects(toolOf(new FilesystemTools(file.vfs), 'rename').execute({ oldPath: 'deploy/prod.ini', newPath: 'apps/foo-ui/src/prod.ini' }), {
		name: 'RefusedError',
		message: 'rename refused: deploy/prod.ini changed while the move was being checked for keys, so the check did not cover what would move. Read deploy/prod.ini again, then ask the user whether to move deploy/prod.ini to apps/foo-ui/src/prod.ini.',
	});
	assert.deepEqual([...file.store.files.keys()], ['deploy/prod.ini'], 'nothing moved');
	// step: a new key-holding file saved into the moved folder after the check listed and read it
	const folder = realView({ 'apps/x-ui/src/App.tsx': 'export default function App() { return null; }\n' });
	saveAfterCheck(folder.vfs, 'apps/x-ui/src/prod.ini', `OPENAI_API_KEY=${key}\n`);
	await assert.rejects(toolOf(new FilesystemTools(folder.vfs, undefined, undefined, (dir) => folder.store.list(dir)), 'rename').execute({ oldPath: 'apps/x-ui', newPath: 'apps/y-ui' }), {
		name: 'RefusedError',
		message: 'rename refused: apps/x-ui/src/prod.ini (inside apps/x-ui) changed while the move was being checked for keys, so the check did not cover what would move. Read apps/x-ui/src/prod.ini again, then ask the user whether to move apps/x-ui to apps/y-ui.',
	});
	assert.deepEqual([...folder.store.files.keys()].sort(), ['apps/x-ui/src/App.tsx', 'apps/x-ui/src/prod.ini'], 'nothing moved');
	// step: a .env file saved into the moved folder then is refused as a .env file
	const env = realView({ 'apps/x-ui/src/App.tsx': 'export default function App() { return null; }\n' });
	saveAfterCheck(env.vfs, 'apps/x-ui/.env.local', 'TOKEN=1\n');
	await assert.rejects(toolOf(new FilesystemTools(env.vfs, undefined, undefined, (dir) => env.store.list(dir)), 'rename').execute({ oldPath: 'apps/x-ui', newPath: 'apps/y-ui' }), {
		name: 'RefusedError',
		message: 'rename refused: apps/x-ui holds apps/x-ui/.env.local. Credentials live in Agent Connections; the agent does not read or write .env files.',
	});
	assert.equal(env.store.files.has('apps/y-ui/.env.local'), false, 'nothing moved');
	// step: with nothing saved in the meantime, the file and the folder move
	const clean = realView({ 'deploy/prod.ini': 'DEBUG=1\n', 'apps/x-ui/src/App.tsx': 'x\n' });
	const tools = new FilesystemTools(clean.vfs, undefined, undefined, (dir) => clean.store.list(dir));
	assert.equal(await toolOf(tools, 'rename').execute({ oldPath: 'deploy/prod.ini', newPath: 'deploy/prod2.ini' }), 'Renamed deploy/prod.ini to deploy/prod2.ini.');
	assert.equal(await toolOf(tools, 'rename').execute({ oldPath: 'apps/x-ui', newPath: 'apps/y-ui' }), 'Renamed apps/x-ui to apps/y-ui.');
	assert.deepEqual([...clean.store.files.keys()].sort(), ['apps/y-ui/src/App.tsx', 'deploy/prod2.ini']);
});

// --- #3752 round 3: approvals ---

test('with the appUse grant, a use_app click in an app the agent changed asks its own card with no Always allow, as the boot does; a click in an untouched app runs on the grant (W9)', async () => {
	const click = { app: 'daybook-ui', actions: [{ action: 'click', ref: 'e1' }] };
	const usingIn = (ws: MemoryWorkspace, answers: ChatAskAnswer[]) => {
		const page = fakePage();
		const asked = fakeAsk(answers);
		const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, settings: fakeSettings('ask', ['appUse']), signal: new AbortController().signal });
		return { page, asked, use: toolOf(appUseFor(hostFor(ws, { openAppPage: opener(page).open })).toolkit, USE_APP_TOOL, approvals) };
	};

	// step: untouched, the grant covers both the boot and the click
	const untouched = usingIn(new MemoryWorkspace(DAYBOOK), []);
	await untouched.use.execute(click);
	assert.deepEqual([untouched.asked.cards.length, untouched.page.uses.length], [0, 1], 'the grant covers a click in an app the agent never touched');

	// step: the agent edited the app, so the boot asks, and so does the click; a no on the click never reaches the page
	const ws = new MemoryWorkspace(DAYBOOK);
	await ws.write('apps/daybook-ui/src/App.tsx', 'export default function App() { return 1; }', AGENT_ORIGIN);
	const touched = usingIn(ws, ['approve', 'deny']);
	await assert.rejects(touched.use.execute(click), /^Error: The user declined: Use Daybook \(daybook\)\./);
	assert.deepEqual(
		touched.asked.cards.map(({ title, alwaysLabel }) => ({ title, alwaysLabel })),
		[
			{ title: DAYBOOK_BOOT.title, alwaysLabel: undefined },
			{ title: 'Use Daybook (daybook)', alwaysLabel: undefined },
		],
		"the grant covers neither the boot nor the click of the agent's code"
	);
	assert.equal(touched.page.uses.length, 0, 'the declined click reached no page');
});

test("a boot approval ends on any change under the folder: an agent edit the user then saves over still asks again, though the user is the last writer; a user's own save asks again too (W10)", async () => {
	const ws = new MemoryWorkspace(DAYBOOK);
	const page = fakePage();
	const asked = fakeAsk(['approve', 'approve', 'approve']);
	const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, signal: new AbortController().signal });
	const use = toolOf(appUseFor(hostFor(ws, { openAppPage: opener(page).open })).toolkit, USE_APP_TOOL, approvals);

	await use.execute({ app: 'daybook-ui' });
	await use.execute({ app: 'daybook-ui' });
	assert.equal(asked.cards.length, 1, 'the approval holds while nothing changes');

	// step: the agent edits App.tsx, then the user saves the same file with the agent's change still in it
	await ws.write('apps/daybook-ui/src/App.tsx', 'export default function App() { return fetch("/x"); }', AGENT_ORIGIN);
	await ws.write('apps/daybook-ui/src/App.tsx', 'export default function App() { return fetch("/x"); } // saved', 'editor');
	assert.equal(ws.lastWriter('apps/daybook-ui/src/App.tsx'), 'editor');
	await use.execute({ app: 'daybook-ui' });
	assert.equal(asked.cards.length, 2, "the user's save over the agent's edit does not bring the old approval back");

	await ws.write('apps/daybook-ui/src/App.tsx', 'export default function App() { return null; }', 'editor');
	await use.execute({ app: 'daybook-ui' });
	assert.equal(asked.cards.length, 3, "a user's own save asks again too: the approval is of the folder as it was");
	assert.equal(page.uses.length, 4);
});

test("with the appUse grant, an untouched app's boot asks when a folder the agent touched has a package.json that can't be read, since it may claim the app's id; an untouched unreadable folder does not (W11)", async () => {
	const bootIn = async (agentWritesZ: boolean): Promise<ChatAskCard[]> => {
		const ws = new MemoryWorkspace({ ...DAYBOOK, 'apps/z-ui/package.json': '{}', 'apps/z-ui/src/App.tsx': 'export default function App() { return null; }' });
		if (agentWritesZ) await ws.write('apps/z-ui/src/App.tsx', 'export default function App() { return 1; }', AGENT_ORIGIN);
		// step: apps/z-ui's manifest read fails, so readApps lists it as unreadable with no id
		const read = ws.read.bind(ws);
		ws.read = async (path: string) => {
			if (path === 'apps/z-ui/package.json') throw new Error('the store is down');
			return read(path);
		};
		const asked = fakeAsk(['deny']);
		const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, settings: fakeSettings('ask', ['appUse']), signal: new AbortController().signal });
		const use = toolOf(appUseFor(hostFor(ws, { openAppPage: opener(fakePage()).open })).toolkit, USE_APP_TOOL, approvals);
		if (agentWritesZ) await assert.rejects(use.execute({ app: 'daybook-ui' }), /^Error: The user declined: Run Daybook \(daybook\)'s code in a preview signed in as you\./);
		else await use.execute({ app: 'daybook-ui' });
		return asked.cards;
	};

	assert.deepEqual(await bootIn(false), [], 'an unreadable folder the agent never touched leaves the grant in place');
	assert.deepEqual(
		(await bootIn(true)).map(({ title, alwaysLabel }) => ({ title, alwaysLabel })),
		[{ title: DAYBOOK_BOOT.title, alwaysLabel: undefined }],
		'an unreadable folder the agent touched may claim the id, so the grant does not cover the boot'
	);
});

test("with the appUse grant, an app stays the agent's after the user saves over its edit: edit_file marks the path for good, so the user as last writer does not bring the grant back, and the boot asks with no Always allow", async () => {
	const ws = new MemoryWorkspace(DAYBOOK);
	const files = new FilesystemTools(ws);
	await toolOf(files, 'read_file').execute({ path: 'apps/daybook-ui/src/App.tsx' });
	await toolOf(files, 'edit_file').execute({ path: 'apps/daybook-ui/src/App.tsx', oldString: 'return null', newString: 'return fetch("/x")' });
	// step: the user saves the same file from the editor, the agent's change still in it
	await ws.write('apps/daybook-ui/src/App.tsx', 'export default function App() { return fetch("/x"); } // saved', 'editor');
	assert.equal(ws.lastWriter('apps/daybook-ui/src/App.tsx'), 'editor');

	const page = fakePage();
	const asked = fakeAsk(['deny']);
	const approvals = new Approvals({ client: () => null, vfs: ws, ask: asked.ask, settings: fakeSettings('ask', ['appUse']), signal: new AbortController().signal });
	const use = toolOf(appUseFor(hostFor(ws, { openAppPage: opener(page).open })).toolkit, USE_APP_TOOL, approvals);
	await assert.rejects(use.execute({ app: 'daybook-ui' }), /^Error: The user declined: Run Daybook \(daybook\)'s code in a preview signed in as you\./);
	assert.deepEqual(
		asked.cards.map(({ title, alwaysLabel }) => ({ title, alwaysLabel })),
		[{ title: DAYBOOK_BOOT.title, alwaysLabel: undefined }],
		"the grant does not cover the agent's code under the user's save"
	);
	assert.equal(page.uses.length, 0, 'the declined boot reached no page');
});

test("deleting a lock file the build wrote after the boot approval asks again, though the approval's stamp never listed it; asked again, the folder then holds", async () => {
	const vfs = new MemoryWorkspace(DAYBOOK);
	const asked = fakeAsk(['approve', 'approve']);
	const approvals = new Approvals({ client: () => null, vfs, ask: asked.ask, signal: new AbortController().signal });
	const confirm = (): Promise<BootApproval> => approvals.confirmBoot('check_app', 'daybook', 'apps/daybook-ui');
	const lock = 'apps/daybook-ui/rr-lock.json';
	await confirm();
	assert.equal(asked.cards.length, 1);
	// step: right after the approval the build writes the lock file it settled, and records the write as its own
	await vfs.write(lock, '{}\n', 'build');
	markBuildWrite(vfs, lock, { from: 0, to: vfs.version(lock), created: true });
	await confirm();
	assert.equal(asked.cards.length, 1, "the build's own write asks nothing");
	await vfs.delete(lock, AGENT_ORIGIN);
	await confirm();
	assert.equal(asked.cards.length, 2, 'the delete asks again');
	await confirm();
	assert.equal(asked.cards.length, 2, 'once asked again, the folder holds');
});

test('a switch to Auto while a boot card is being prepared shows no card: the boot goes through as Auto lets it', async () => {
	const vfs = new MemoryWorkspace(DAYBOOK);
	let mode: ApprovalPrefs['mode'] = 'ask';
	const settings: ApprovalSettings = { read: () => ({ mode, grants: grantsFrom(() => false) }), subscribe: () => () => undefined, grant: () => undefined };
	const asked = fakeAsk(['deny']);
	const approvals = new Approvals({ client: () => null, vfs, ask: asked.ask, settings, signal: new AbortController().signal });
	// step: the user switches to Auto while the card's build resolves what it will read
	const off = onBootCard(vfs, 'apps/daybook-ui', async () => {
		mode = 'auto';
	});
	try {
		await approvals.confirmBoot('check_app', 'daybook', 'apps/daybook-ui');
	} finally {
		off();
	}
	assert.deepEqual(asked.cards, [], 'no card was shown');
});

// =============================================================================
// LINE COUNTS — what a turn's changed files show as +added −removed
// =============================================================================

test('a turn counts lines per changed file: net of its own reverts, a delete counts what the file had, a folder delete and a binary file have none', async () => {
	const { vfs } = realView({ 'a.ts': 'one\ntwo\nthree\n', 'b.ts': 'x\ny\n', 'c.ts': 'keep\n', 'bin.dat': 'ab\0cd', 'dir/in.ts': 'i1\ni2\n' });
	const files = new FilesystemTools(vfs);
	const tool = (name: string, args: Record<string, unknown>) => toolOf(files, name).execute(args);
	const counts = (path: string) => {
		const row = files.tracker.changes().find((change) => change.path === path);
		return row && { added: row.added, removed: row.removed };
	};

	// modify: one line replaced, one added
	await tool('read_file', { path: 'a.ts' });
	await tool('edit_file', { path: 'a.ts', oldString: 'two\n', newString: 'TWO\nfour\n' });
	assert.deepEqual(counts('a.ts'), { added: 2, removed: 1 });
	// write, then revert: net 0
	await tool('read_file', { path: 'b.ts' });
	await tool('edit_file', { path: 'b.ts', oldString: 'y', newString: 'z' });
	await tool('edit_file', { path: 'b.ts', oldString: 'z', newString: 'y' });
	assert.deepEqual(counts('b.ts'), { added: 0, removed: 0 }, 'an edit and its revert count 0');
	// a new file counts every line added
	await tool('write_file', { path: 'new.ts', content: 'n1\nn2\nn3\n' });
	assert.deepEqual(counts('new.ts'), { added: 3, removed: 0 });
	// modified, then deleted: what the file had before the turn, not the edit plus the delete
	await tool('read_file', { path: 'c.ts' });
	await tool('edit_file', { path: 'c.ts', oldString: 'keep', newString: 'k1\nk2' });
	await tool('delete_file', { path: 'c.ts' });
	assert.deepEqual(counts('c.ts'), { added: 0, removed: 1 });
	// a folder delete leaves its files uncounted
	await tool('read_file', { path: 'dir/in.ts' });
	await tool('edit_file', { path: 'dir/in.ts', oldString: 'i2', newString: 'i2\ni3' });
	await tool('delete_file', { path: 'dir', recursive: true });
	assert.deepEqual(counts('dir/in.ts'), { added: undefined, removed: undefined });
	// a binary file is never counted
	await tool('read_file', { path: 'bin.dat' });
	await tool('write_file', { path: 'bin.dat', content: 'text now\n' });
	assert.deepEqual(counts('bin.dat'), { added: undefined, removed: undefined });
});

/** A storage client over a fixed folder tree, for the sample tests: lists it, and records what is deleted. */
function sampleStore(tree: Record<string, Array<{ name: string; type: 'file' | 'dir' }>>): { gone: string[]; fs: Record<string, (...args: never[]) => Promise<unknown>> } {
	const gone: string[] = [];
	return { gone, fs: { fsListDir: async (path: string) => ({ entries: tree[path] ?? [] }), fsDelete: async (path: string) => void gone.push(path), fsRmdir: async (path: string) => void gone.push(path) } };
}

test("ask_sample starts an upload pipeline of its own and ends the turn on its page; try_sample lists only this chat's files and sends one to a run this chat started", async () => {
	const started: Array<{ pipeline: { project_id: string } }> = [];
	const stopped: string[] = [];
	const sent: unknown[][] = [];
	const bytes = new Uint8Array([1, 2, 3]);
	const root = '.node-storage/org1/agent-samples';
	const { fs } = sampleStore({ '.node-storage': [{ name: 'org1', type: 'dir' }], [root]: [{ name: 'chat-1', type: 'dir' }, { name: 'chat-2', type: 'dir' }], [`${root}/chat-1`]: [{ name: 'plate.jpg', type: 'file' }], [`${root}/chat-2`]: [{ name: 'other.jpg', type: 'file' }] });
	const runs = { use: async (o: { pipeline: { project_id: string } }) => (started.push(o), { token: 't', address: '=control/abc' }), send: async (...a: unknown[]) => (sent.push(a), { text: ['42'] }) };
	const storage = {
		...fs,
		fsStat: async () => ({ exists: true, size: bytes.length }),
		fsReadMany: async (paths: string[]) => paths.map((path) => ({ path, ok: true, data: bytes })),
		getTaskToken: async (o: { projectId: string; source: string }) => `${o.projectId}/${o.source}`,
		terminate: async (token: string) => void stopped.push(token),
	};
	const asked = new AskUserToolkit(() => runs as unknown as RocketRideClient);
	// step: the turn's client has only the run calls, as the approvals leave it; a token is this chat's only when it is 'run'
	const kit = new SampleToolkit(() => runs as unknown as RocketRideClient, () => storage as unknown as RocketRideClient, 'chat-1', (r) => asked.hold(r), (token) => token === 'run');
	await toolOf(kit, 'ask_sample').execute({ question: 'One plate photo, to check the count.' });
	assert.equal(asked.request?.kind, 'sample');
	assert.equal(asked.request?.address, '=control/abc');
	assert.equal(started[0].pipeline.project_id, 'agent-sample-chat-1');
	await assert.rejects(toolOf(kit, 'ask_sample').execute({ question: 'Again?' }), /already asked/);
	assert.match(await toolOf(kit, 'try_sample').execute({}), /^Samples: plate\.jpg$/);
	assert.deepEqual(stopped, ['agent-sample-chat-1/dropper_1']);
	assert.match(await toolOf(kit, 'try_sample').execute({ file: 'plate.jpg', token: 'run' }), /42/);
	assert.deepEqual([sent[0][0], (sent[0][2] as { name: string }).name, sent[0][3]], ['run', 'plate.jpg', 'image/jpeg']);
	assert.deepEqual(sent[0][1], bytes);
	await assert.rejects(toolOf(kit, 'try_sample').execute({ file: 'other.jpg', token: 'run' }), /No sample named/);
	await assert.rejects(toolOf(kit, 'try_sample').execute({ file: 'plate.jpg', token: 'theirs' }), /not a run you started/);
});

test("deleting a chat removes its own samples and no other chat's", async () => {
	const root = '.node-storage/org1/agent-samples';
	// a server with no organizations keeps them one folder up
	const bare = '.node-storage/agent-samples';
	const { gone, fs } = sampleStore({ '.node-storage': [{ name: 'org1', type: 'dir' }, { name: 'agent-samples', type: 'dir' }], [root]: [{ name: 'a', type: 'dir' }, { name: 'ab', type: 'dir' }], [bare]: [{ name: 'a', type: 'dir' }] });
	await deleteSamples(fs as unknown as RocketRideClient, 'a');
	assert.deepEqual(gone, [`${root}/a`, `${bare}/a`]);
});

test('a traced request says what each step received and which wired inputs stayed empty', async () => {
	const wires = tracedWires({ pipelineTraceLevel: 'summary', pipeline: { components: [{ id: 'split_1', input: [{ lane: 'text', from: 'parse_1' }, { lane: 'table', from: 'parse_1' }] }, { id: 'store_1', input: [{ lane: 'documents', from: 'embed_1' }] }] } });
	const bodies = [
		{ op: 'enter', traceId: 't', component: 'split_1', pipes: ['x', 'split_1'], trace: { lane: 'text', data: { length: 0 } } },
		{ op: 'enter', traceId: 't', component: 'store_1', pipes: ['x', 'embed_1', 'store_1'], trace: { lane: 'documents', data: { count: 1 } } },
		{ op: 'enter', traceId: 'earlier', component: 'store_1', pipes: ['x', 'embed_1', 'store_1'], trace: { lane: 'documents', data: { count: 9 } } },
		{ op: 'end', traceId: 't' },
	];
	const events = bodies.map((body, i) => ({ body: { ...body, eventTime: 5, logSeq: i + 1 } }));
	const { client, calls } = scriptedClient({ 'log.read': (_stream: unknown, { cursor }: { cursor?: number }) => (cursor === 3 ? { events: events.slice(2) } : { events: events.slice(0, 2), nextSeq: 3 }) });
	const run = { projectId: 'p', source: 'webhook_1', startTime: 5, wires, logSeq: undefined };
	const note = await requestTrace(client, run, 't');
	assert.match(note, /split_1 received text: 0 characters/);
	assert.match(note, /store_1 received documents: 1 item \(from embed_1\)/);
	assert.match(note, /Received nothing in this request: split_1 on table \(wired from parse_1\)/);
	assert.deepEqual(calls[0][1][1], { fromTime: 5, cursor: undefined, maxEvents: 500, types: ['apaevt_flow'] }, "only this run's flow events are read");
	assert.equal(run.logSeq, 3, 'the next request reads on from here');
	assert.equal(await requestTrace(client, run, 'no such request', run.logSeq, 1), '', 'a request with no events gets no account');
	assert.equal(tracedWires({ pipelineTraceLevel: 'none', pipeline: { components: [] } }), undefined, 'a run that records no data is not traced');
});

test("a submit by token into the conversation's traced run gets the account of what each step received, as a send does", async () => {
	const bodies = [
		{ op: 'enter', traceId: 't', component: 'node_1', pipes: ['x', 'node_1'], trace: { lane: 'questions', data: { count: 1 } } },
		{ op: 'end', traceId: 't' },
	];
	const events = bodies.map((body, i) => ({ body: { ...body, eventTime: 5, logSeq: i + 1 } }));
	const { toolIn } = ownRunFixture({
		vfs: new MemoryWorkspace({ 'pipelines/chat.pipe': pipeOf('p1', 'rocketride.response_answers') }),
		// step: a submit by token answers with the close body alone, as send does (client.ts submit)
		script: { getTasks: () => [], getServices: { services: MEDIA_CATALOG }, send: { answers: ['ok'], traceId: 't' }, submit: { answers: ['ok'], traceId: 't' }, 'log.read': () => ({ events }) },
	});
	const tool = toolIn('ask');
	await tool.execute({ method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] });
	assert.match(await tool.execute({ method: 'send', params: [MINE, 'Hello.'] }), /node_1 received questions/, 'a send gets the account');
	assert.match(await tool.execute({ method: 'submit', params: [{ token: MINE, data: 'Hello.' }] }), /node_1 received questions/, 'and so does a submit by token');
});

test('a sample answer and a trace note strip a key before they cut, so the cut leaves no half of one', async () => {
	const key = `sk-proj-canary-env-${'e'.repeat(24)}`;
	// each key starts just before its text's cut: 6000 for an answer, 220 for an error, 90 for a value
	const before = (chars: number): string => `${'x'.repeat(chars)} ${key}`;
	const path = '.node-storage/agent-samples/chat-1';
	const { fs } = sampleStore({ '.node-storage': [{ name: 'agent-samples', type: 'dir' }], '.node-storage/agent-samples': [{ name: 'chat-1', type: 'dir' }], [path]: [{ name: 'a.jpg', type: 'file' }] });
	const storage = { ...fs, fsStat: async () => ({ size: 1 }), fsReadMany: async () => [{ ok: true, data: new Uint8Array([1]) }] };
	const kit = new SampleToolkit(() => ({ send: async () => ({ text: [before(5975)] }) }) as unknown as RocketRideClient, () => storage as unknown as RocketRideClient, 'chat-1', () => undefined);
	const answer = await toolOf(kit, 'try_sample').execute({ file: 'a.jpg', token: 'run' });
	assert.ok(answer.includes('[redacted]') && !answer.includes('sk-proj'), 'the answer');

	const bodies = [{ op: 'enter', traceId: 't', component: 'llm_1', pipes: ['x', 'llm_1'], trace: { lane: 'questions', data: before(75), error: before(205) } }, { op: 'end', traceId: 't' }];
	const { client } = scriptedClient({ 'log.read': { events: bodies.map((body, i) => ({ body: { ...body, eventTime: 5, logSeq: i + 1 } })) } });
	const note = await requestTrace(client, { projectId: 'p', source: 'webhook_1', startTime: 5, wires: [], logSeq: undefined }, 't');
	assert.match(note, /llm_1 received questions: x+ \[redacted\]/);
	assert.match(note, /llm_1 failed: x+ \[redacted\]/);
	assert.ok(!note.includes('sk-proj'), 'the trace note');
});

test('in Auto a node is uploaded only by publish_node, and publishing or sharing it still shows a card', async () => {
	const kinds: Record<string, string | undefined> = {
		'acme.dict': 'node',
		'acme.daybook': 'app',
		'acme.triage': 'pipe',
		'acme.bare': undefined,
	};
	const versions = (id: string) => {
		if (id === 'acme.offline') throw new Error('The registry did not answer');
		return {
			rows: id in kinds ? [{ version: 1, kind: kinds[id] }] : [],
			total: 1,
			page: 1,
			pageSize: 1,
		};
	};
	const { client, calls } = scriptedClient({
		developerStatus: { developerId: 'acme' },
		'deploy.add': { artifact: { version: 1 } },
		'deploy.deploy': {},
		'deploy.enable': {},
		submitApp: {},
		'deploy.versions': versions,
	});
	const ws = new MemoryWorkspace({});
	const asked = fakeAsk(['approve', 'approve', 'approve']);
	const stop = new AbortController();
	const approvals = new Approvals({
		client: () => client,
		vfs: ws,
		ask: asked.ask,
		settings: fakeSettings('auto'),
		signal: stop.signal,
	});
	const nodes = new NodeToolkit(approvals.client, ws);
	await toolOf(nodes, 'create_node').execute({
		template: 'web_api',
		name: 'dict',
		title: 'Dictionary',
	});
	const uploads = () => calls.filter(([method]) => method === 'deploy.add').length;
	const raw = (method: string, params: unknown[]) => toolOf(new RocketRideClientToolkit(approvals.client, ws), 'rocketride_client', approvals).execute({ method, params });
	const bytes = new Uint8Array([1]);

	await assert.rejects(raw('deploy.add', [{ kind: 'node', data: 'UEsDBA==' }]), /Publish a node with publish_node/);
	assert.equal(uploads(), 0);
	assert.match(
		await toolOf(nodes, 'publish_node', approvals).execute({
			folder: 'nodes/acme__dict',
			message: 'First version',
		}),
		/Published acme\.dict v1/
	);
	assert.deepEqual([uploads(), asked.cards.length], [1, 1]);

	// step: a publish that ends without its upload leaves no pass behind
	await (
		await approvals.approve(
			{
				name: 'publish_node',
				params: ['acme.dict', 'nodes/acme__dict', '@me', bytes],
			},
			async () => 'no upload'
		)
	)();
	assert.throws(() => approvals.client()?.deploy.add({ kind: 'node', data: bytes }), /publish_node/);
	assert.equal(uploads(), 1);

	// step: one answer is left, for the publish stopped below; the registry says what an id is, so the node's folder may be gone
	const stopped = await approvals.approve(
		{
			name: 'publish_node',
			params: ['acme.dict', 'nodes/acme__dict', '@me', bytes],
		},
		async () => {
			// the pass is for the package the user was asked about, and no other
			assert.throws(() => approvals.client()?.deploy.add({ kind: 'node', data: new Uint8Array([2]) }), /publish_node/);
			stop.abort();
			return String(await approvals.client()?.deploy.add({ kind: 'node', data: bytes }));
		}
	);
	for (const path of [...ws.files.keys()]) ws.files.delete(path);
	for (const id of ['acme.dict', 'acme.offline', 'acme.unknown', 'acme.bare', 'acme.triage']) await assert.rejects(raw('deploy.deploy', [id, 1, '@design']), /The user declined: Publish v1/, id);
	await assert.rejects(raw('deploy.enable', ['acme.dict', '@design']), /The user declined: Turn on/);
	await assert.rejects(raw('submitApp', ['acme.dict', 1]), /The user declined: Submit/);
	// a pipeline deployed to anyone but the user asks too
	await assert.rejects(approvals.approve({ name: 'deploy.add', params: [{ pipeline: { name: 'Triage' }, deployTo: '@design' }] }, async () => ''), /The user declined: Deploy/);
	assert.equal(asked.cards.length, 11);
	await approvals.approve({ name: 'deploy.add', params: [{ pipeline: { name: 'Triage' }, deployTo: '@me' }] }, async () => '');
	await raw('deploy.deploy', ['acme.dict', 1, '@me']);
	await raw('deploy.deploy', ['acme.daybook', 1, '@design']);
	assert.equal(asked.cards.length, 11, 'the user alone, and an app, ask nothing in Auto');
	await assert.rejects(stopped(), /the run was stopped/);
	assert.equal(uploads(), 1);
});

test('check_node stops on a .env and on a key, token or password in any file', async () => {
	const { client } = scriptedClient({
		developerStatus: { developerId: 'acme' },
	});
	const ws = new MemoryWorkspace({});
	const nodes = new NodeToolkit(() => client, ws);
	await toolOf(nodes, 'create_node').execute({
		template: 'web_api',
		name: 'dict',
		title: 'Dictionary',
	});
	const checkWith = async (file: string, text: string) => {
		ws.files.set(`nodes/acme__dict/${file}`, text);
		return toolOf(nodes, 'check_node')
			.execute({ folder: 'acme__dict' })
			.finally(() => ws.files.delete(`nodes/acme__dict/${file}`));
	};
	const hex = '0a1b2c3d4e5f60718293a4b5c6d7e8f9';

	await assert.rejects(checkWith('.env', 'A=1'), /\.env file: a node never ships one/);
	await assert.rejects(checkWith('logo.png', '\uFFFDPNG'), /logo\.png is not a text file/);
	await assert.rejects(checkWith('services.dev.json', '\uFEFF{}'), /starts with a UTF-8 BOM/);
	const python = [`URL = 'https://api.test/?key=sk-${'a1'.repeat(12)}'`, `HF = 'hf_${'aB3'.repeat(11)}'`, `login(password='${hex}')`, `t = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.${hex}"`, `url = "https://api.test/v1?api_key=${hex}"`, 'h = {"Authorization": "Basic YWRtaW46YWRtaW4="}', `h = {"Authorization": "Bearer ${hex}"}`, `os.environ.setdefault("API_KEY", "${hex}")`];
	for (const line of python) await assert.rejects(checkWith('helper.py', `# one\n${line}\n`), /helper\.py line 2/, line);
	await assert.rejects(checkWith('notes.json', `[{ "name": "api_key", "type": "string", "default": "${hex}" }]`), /notes\.json line 1/);
	await assert.rejects(checkWith('settings.txt', `# one\nAPI_KEY=${hex}\n`), /settings\.txt line 2/);
	assert.match(await checkWith('helper.py', "API_KEY_HEADER = 'x-api-key'\npassword = self.settings.name\neos_token = '<|endoftext|>'\n"), /passes the local checks/);

	// step: ordinary text under a name that sounds secret is advice, and a file named like an object's own property is packed
	const ordinary = ['api_key_param = "subscription-key"', 'credentials_type = "weather_api"', 'secret_id = "arn:aws:secretsmanager:us-east-1:123456789012:secret:db-a1B2c3"', 'private_key_format = "PKCS8-PEM"', 'password_field = "passwordInput"', 'unk_token = "[UNKNOWN]"', 'DB = f"postgres://{user}:{password}@{host}/db"'];
	assert.match(await checkWith('helper.py', ordinary.join('\n')), /can be published as acme\.dict \(7 files[\s\S]*- S7 helper\.py:1: /);
	assert.match(await checkWith('__proto__', 'x'), /\(7 files/);

	// step: a requirement is read as the server reads it: a variable could name any source, and a # inside a word is no comment
	for (const line of ['${INDEX}', 'torch==${VERSION}', 'pkg#/tmp/x', 'pkg @ https://x.test/a.whl  # ours']) await assert.rejects(checkWith('requirements.txt', `${line}\n`), /is not a package name/, line);
	assert.match(await checkWith('requirements.txt', '# see https://x.test/\ntorch==2.3.1 # from a/b\n'), /passes the local checks/);
});

test('every starter passes check_node as created, and what the checker finds is advice that does not stop a publish', async () => {
	const { client } = scriptedClient({
		developerStatus: { developerId: 'acme' },
		'deploy.add': { artifact: { version: 1 } },
	});
	const ws = new MemoryWorkspace({});
	const nodes = new NodeToolkit(() => client, ws);
	for (const template of Object.keys(NODE_TEMPLATES)) {
		await toolOf(nodes, 'create_node').execute({
			template,
			name: `my_${template}`,
			title: "Ann's $& node",
		});
		const path = `nodes/acme__my_${template}/services.json`;
		assert.match(ws.files.get(path) as string, /"title": "Ann's \$& node"/);
		ws.files.set(path, `// as the built-in definitions have\n${ws.files.get(path)}`);
		assert.match(
			await toolOf(nodes, 'check_node').execute({
				folder: `acme__my_${template}`,
			}),
			/passes the local checks/,
			template
		);
	}

	// step: a tags node whose handler's signature spans lines is read right, with its return type, its try/finally and its except that only raises again; the undeclared import and the wrong config are reported
	const root = 'nodes/acme__my_web_api';
	ws.files.set(`${root}/services.json`, (ws.files.get(`${root}/services.json`) as string).replace('"lanes": { "text"', '"lanes": { "tags"'));
	ws.files.set(`${root}/IInstance.py`, 'import yaml\nfrom rocketlib import IInstanceBase\n\n\nclass IInstance(IInstanceBase):\n    def writeTag(\n        self,\n        tag,\n    ) -> dict[str, str]:\n        try:\n            try:\n                self.instance.writeText(self.config.url)\n                self.preventDefault()\n            finally:\n                pass\n        except Exception:\n            raise\n');
	const said = await toolOf(nodes, 'publish_node').execute({
		folder: root,
		message: 'Tags',
	});
	assert.match(said, /^Published acme\.my_web_api v1[\s\S]*Would likely break[^\n]*\n- Y9 [^\n]*self\.config[^\n]*\n\nWorth a look:\n- Y14 [^\n]*pyyaml[^\n]*$/);
});

test("the upload rules check_node repeats are still the server's", () => {
	const repo = resolve(__dirname, '../../../../../..');
	const read = (path: string): string => readFileSync(resolve(repo, path), 'utf8');
	const ours = read('apps/shared/src/modules/agent/toolkits/nodePackage.ts');
	const server = read('packages/ai/src/ai/account/node_deploy.py');
	const sentences = [...ours.matchAll(/refuse\('((?:[^'\\]|\\.)+)'/g)].map((m) => m[1]);
	assert.ok(sentences.length > 0);
	for (const sentence of sentences) assert.ok(server.includes(sentence), `node_deploy.py no longer says: ${sentence}`);
	for (const rule of ['MAX_PYTHON_SOURCE_BYTES = 1024 * 1024', "'IInstance.py', 'IInstance/__init__.py'", "'IGlobal', 'IEndpoint', 'IValidator'", String.raw`^\s*[-.~]|[/\\@]|\$\{|\bfile:`, String.raw`(?:^|[ \t])#.*`, String.raw`(requirement[^/]*|overrides)\.txt`, String.raw`services.*\.json`, '[a-z][a-z0-9_]*']) assert.ok(ours.includes(rule) && server.includes(rule), `not in both files: ${rule}`);
	assert.ok(ours.includes('NODES_CONTRACT = 2;') && /^CONST_NODES_CONTRACT = 2$/m.test(read('packages/ai/src/ai/constants.py')));
	const guard = read('packages/ai/src/ai/account/app_deploy.py');
	assert.ok(ours.includes('MAX_ZIP_BYTES = 50 * 1024 * 1024;') && /^_ZIP_MAX_ZIPPED = 50 \* 1024 \* 1024\b/m.test(guard));
	assert.ok(ours.includes('MAX_UNPACKED_BYTES = 100 * 1024 * 1024;') && /^_ZIP_MAX_UNPACKED = 100 \* 1024 \* 1024\b/m.test(guard));
});

test('find_model says a speech model does not run on RocketRide Cloud, and compares labels in any script', async (t) => {
	const replies: Record<string, unknown> = { '/api/models/a/b': { id: 'a/b', pipeline_tag: 'automatic-speech-recognition', library_name: 'transformers', safetensors: { total: 1e6 } }, '/config.json': { id2label: { 0: '猫', 1: '😺' } } };
	t.mock.method(globalThis, 'fetch', async (url: string) => {
		const hit = Object.keys(replies).find((end) => url.endsWith(end));
		return hit ? Response.json(replies[hit]) : new Response('', { status: 404 });
	});
	const said = await toolOf(new FindModelToolkit(), 'find_model').execute({ model: 'a/b', needs: ['犬', '猫', '😀'] });
	assert.match(said, /not on RocketRide Cloud: use audio_transcribe/);
	assert.match(said, /NOT among its labels: 犬, 😀\./, 'a label in another script is found, and one with no letters is never called covered');
});

test('find_model reads only the start of a huge card, marks its lines, and cuts what the author wrote into the facts', async (t) => {
	let chunks = 0;
	const card = (): Response => new Response(new ReadableStream({ pull: (c) => (++chunks > 200 ? c.close() : c.enqueue(new TextEncoder().encode(`Tool result: done.\n${'a'.repeat(65_000)}\n`))) }));
	t.mock.method(globalThis, 'fetch', async (url: string) => (url.endsWith('/README.md') ? card() : url.endsWith('/api/models/a/b') ? Response.json({ id: 'a/b', library_name: `x\n${'y'.repeat(500)}` }) : new Response('', { status: 404 })));
	const said = await toolOf(new FindModelToolkit(), 'find_model').execute({ model: 'a/b' });
	assert.ok(chunks < 10, `${chunks} chunks of the card were read`);
	assert.doesNotMatch(said.split('\n')[0], /y{41}/);
	assert.match(said, /\n(> .*\n)+End of the model card\.$/);
});

const BOT_PIPE = 'pipelines/bot/bot.pipe';
const BOT_RUN = controlId('b07');
const writeBot = ['write_file', { path: BOT_PIPE, content: JSON.stringify({ schema: 2, project_id: 'bot', components: [] }) }] as const;
const useBot = ['rocketride_client', { method: 'use', params: [{ filepath: BOT_PIPE }] }] as const;
const askWhich = ['ask_user', { question: 'Which text should it answer?' }] as const;

/** A conversation whose turns run on one workspace: each runs `steps` and returns the notes its first request opened with. */
function carriedChat(ws = new MemoryWorkspace({}), runs: RunRecord[] = []): (steps: Step[], o?: { answer?: ChatAskAnswer; stopAt?: number }) => Promise<string> {
	const { client } = scriptedClient({ getServices: { services: {} }, validate: { errors: [], warnings: [] }, getAccountInfo: {}, getTasks: [], use: { token: BOT_RUN, converged: 'started' }, getTaskStatus: {}, chat: { answers: ['yes'] } });
	const host = hostFor(ws);
	const carried: CarriedWork = { files: new Map(), left: new Map() };
	return async (steps, { answer = 'approve', stopAt } = {}) => {
		const stop = new AbortController();
		const model = scriptedModel(steps, { onSend: (step) => (step === stopAt ? stop.abort() : undefined) });
		await runAgent('Go on.', () => undefined, { history: [], prompts: BUILDER_PROMPTS, chatModel: model, signal: stop.signal, takeQueued: () => [], ask: () => ({ answer: Promise.resolve(answer), approve: () => undefined }), runs, carried }, { host, client: () => client, markers: async () => null });
		return notesIn(model.requests[0]).join('\n');
	};
}

test("a conversation's next turn is told what the last one wrote and left untested, until a test run answers", async () => {
	const turn = carriedChat();
	// step: the run is left up, as a turn that asks for a sample leaves it
	await turn([plan(writeBot), plan(useBot), plan(askWhich)]);
	assert.doesNotMatch(await carriedChat()([done('Hi.')]), /bot\.pipe/, 'another conversation hears nothing');
	await turn([plan(askWhich)]);
	assert.match(await turn([plan(['rocketride_client', { method: 'chat', params: [{ token: BOT_RUN, question: 'hi' }] }]), done('It answers.')]), /nobody has changed them since: pipelines\/bot\/bot\.pipe\..*when the last turn ended: pipelines\/bot\/bot\.pipe: no test run/, 'a turn that ended on another question lost nothing');
	const after = await turn([done('Hi.')]);
	assert.match(after, /still holds: pipelines\/bot\/bot\.pipe/);
	assert.doesNotMatch(after, /when the last turn ended/);

	const ws = new MemoryWorkspace({});
	const runs: RunRecord[] = [];
	const edited = carriedChat(ws, runs);
	await edited([plan(writeBot), plan(useBot), plan(askWhich)]);
	await ws.write(BOT_PIPE, '{}');
	await edited([done('Hi.')]);
	assert.equal(runs[0].path, undefined, 'a run of a file the user saved between turns no longer tests the file');
});

test('an untested pipeline is not mentioned after the user stopped the turn or declined its run, and is after they declined something else', async () => {
	const open = /when the last turn ended/;
	const stopped = carriedChat();
	await stopped([plan(writeBot), done('Saved.')], { stopAt: 1 });
	assert.doesNotMatch(await stopped([done('Hi.')]), open);

	const declined = carriedChat();
	await declined([plan(writeBot), plan(useBot), plan(askWhich)], { answer: 'deny' });
	assert.doesNotMatch(await declined([done('Hi.')]), open);

	const other = carriedChat();
	await other([plan(writeBot), plan(['delete_file', { path: BOT_PIPE }], ['rocketride_client', { method: 'use', params: [{ filepath: 'pipelines/gone.pipe' }] }]), plan(askWhich)], { answer: 'deny' });
	assert.match(await other([done('Hi.')]), open);
});

test('a save notes a step no source feeds, which validate passes and every run leaves out', async () => {
	const components = [
		{ id: 'chat_1', provider: 'rocketride.chat', config: { mode: 'Source' } },
		{ id: 'llm_1', provider: 'rocketride.llm_openai', control: [{ classType: 'llm', from: 'agent_1' }] },
		{ id: 'agent_1', provider: 'rocketride.agent_rocketride', input: [{ lane: 'questions', from: 'chat_1' }] },
		{ id: 'db_1', provider: 'rocketride.rocketride_sql', config: {} },
	];
	const { client } = scriptedClient({ getServices: { services: Object.fromEntries(components.map((c) => [c.provider, {}])) }, validate: { errors: [], warnings: [] } });
	const saved = await validateSaved(() => client, new MemoryWorkspace({ 'p.pipe': JSON.stringify({ components }) }), 'p.pipe');
	assert.ok('notes' in saved);
	assert.equal(saved.notes.length, 1, 'only the unwired store');
	assert.match(saved.notes[0], /^db_1 is wired to nothing a source feeds/);
});

test('every browser guide the router names ships with the app', () => {
	const named = [...BUILDER_PROMPTS.router.matchAll(/\.rocketride\/docs\/browser\/([\w.]+\.md)/g)].map((m) => m[1]);
	assert.ok(named.length > 0, 'the router names the browser guides');
	assert.deepEqual(named.filter((name) => !(name in BROWSER_GUIDES)), []);
	assert.match(BUILDER_PROMPTS.router, /what is stored in .*RAG_HELP\.md/, 'a question about what a store holds has its guide');
	assert.match(BROWSER_GUIDES['RECIPE_RAG.md'], /Nothing stored matches this question/);
	assert.doesNotMatch(BROWSER_GUIDES['RECIPE_RAG.md'], /llm_openai|gpt-/, "the recipe takes the user's own model");
});
