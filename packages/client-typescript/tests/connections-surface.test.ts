/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * The connections surface of the SDK: a node names its connection in its
 * config, the name is found as the caller's own, their home team's, then the
 * organization's. `client.credentials` manages connections and nothing else;
 * a refused run and a validation say, per node, which connection it needs.
 */

import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { describe, it, expect, afterEach, beforeEach, jest } from '@jest/globals';
import * as sdk from '../src/client/index';
import { CredentialsApi } from '../src/client/credentials';
import type { CredentialRecord, CredentialScopes, CredentialTypeInfo } from '../src/client/types/credentials';
import { CommandException, DAPException } from '../src/client/exceptions';
import { executeValidate } from '../src/cli/commands/validate';
import * as common from '../src/cli/common';
import { Output } from '../src/cli/output';

/** What a connection allows: every choice of one setting, values and a pattern of another, a range of a third. */
const ALLOWED: CredentialScopes = { model: '*', database: ['sales', 'logs-*'], size: { min: 1, max: 8 } };

/** A client whose `call` records what it is sent and answers a fixed body. */
function fakeClient(body: unknown) {
	return { call: jest.fn(async () => body) } as any;
}

/** Every `.ts` file under a folder, recursively. */
function sourcesUnder(folder: string): string[] {
	const found: string[] = [];
	for (const entry of fs.readdirSync(folder, { withFileTypes: true })) {
		const full = path.join(folder, entry.name);
		if (entry.isDirectory()) found.push(...sourcesUnder(full));
		else if (entry.name.endsWith('.ts')) found.push(full);
	}
	return found;
}

describe('client.credentials sends what each sub-command takes', () => {
	it('context, types, list, get and delete send their sub-command and arguments', async () => {
		const client = fakeClient({});
		const api = new CredentialsApi(client);
		await api.context();
		await api.types();
		await api.list({ type: 'anthropic', scope: 'team', status: 'active' });
		await api.get('row-1');
		await api.delete('row-1');
		expect(client.call.mock.calls).toEqual([
			['rrext_credentials', { subcommand: 'context' }],
			['rrext_credentials', { subcommand: 'types' }],
			['rrext_credentials', { subcommand: 'list', type: 'anthropic', scope: 'team', status: 'active' }],
			['rrext_credentials', { subcommand: 'get', credentialId: 'row-1' }],
			['rrext_credentials', { subcommand: 'delete', credentialId: 'row-1' }],
		]);
	});

	it('create sends what the connection allows as its map by setting, unchanged', async () => {
		const client = fakeClient({});
		await new CredentialsApi(client).create({ type: 'mysql', scope: 'org', name: 'Sales DB', fields: { host: 'db' }, secretFields: { password: 'p' }, scopes: ALLOWED }).catch(() => undefined);
		expect(client.call.mock.calls).toEqual([['rrext_credentials', { subcommand: 'create', type: 'mysql', scope: 'org', name: 'Sales DB', fields: { host: 'db' }, secretFields: { password: 'p' }, scopes: ALLOWED }]]);
	});

	it('update sends the map whole, and nothing of what a form loaded', async () => {
		const client = fakeClient({});
		await new CredentialsApi(client).update('row-1', { scopes: ALLOWED, ...({ scopesLoaded: { model: '*' } } as object) }).catch(() => undefined);
		expect(client.call.mock.calls).toEqual([['rrext_credentials', { subcommand: 'update', credentialId: 'row-1', scopes: ALLOWED }]]);
	});

	it('update never sends scopesLoaded, whatever a caller passes', async () => {
		const client = fakeClient({});
		await new CredentialsApi(client).update('row-1', { status: 'active', ...({ scopesLoaded: ['sales'] } as object) });
		expect(client.call.mock.calls).toEqual([['rrext_credentials', { subcommand: 'update', credentialId: 'row-1', status: 'active' }]]);
	});

	it('a listed row\'s scopes map and a type\'s scope settings are handed through as the server sends them', async () => {
		const row: CredentialRecord = { id: 'row-1', scope: 'user', scopeId: 'u', scopeName: 'Ada', type: 'mysql', name: 'Sales DB', origin: '', status: 'active', canEdit: true, used: true, fields: {}, scopes: ALLOWED, createdAt: null, updatedAt: null, revision: '1' };
		const kind: CredentialTypeInfo = {
			type: 'anthropic',
			label: 'Anthropic',
			standardName: 'Anthropic',
			description: 'Claude',
			fields: [],
			scopes: [
				{ field: 'model', kind: 'choice', title: 'Model', choices: [{ value: 'claude-haiku-4-5', title: 'Claude Haiku 4.5', service: 'llm_anthropic', serviceTitle: 'Anthropic', deprecated: true }], typed: true },
				{ field: 'size', kind: 'number', title: 'Size', min: 1, max: 64 },
				{ field: 'workspace', kind: 'text', title: 'Workspace', segment: true },
			],
		};
		const api = new CredentialsApi(fakeClient({ credentials: [row], types: [kind] }));
		expect((await api.list()).map((listed) => listed.scopes)).toEqual([ALLOWED]);
		expect((await api.types()).map((listed) => listed.scopes)).toEqual([kind.scopes]);
	});

	it('test sends the connection alone, whatever else a caller passes', async () => {
		const client = fakeClient({ ok: false, available: false });
		const test = new CredentialsApi(client).test as unknown as (...args: unknown[]) => Promise<unknown>;
		await test.call(new CredentialsApi(client), 'row-1', ['docs'], 'store_postgres');
		expect(client.call).toHaveBeenCalledWith('rrext_credentials', { subcommand: 'test', credentialId: 'row-1' });
	});
});

describe('the removed surface is gone', () => {
	it('client.credentials has no overview, use, setDefault or allow', () => {
		const present = ['overview', 'use', 'setDefault', 'allow'].filter((name) => name in CredentialsApi.prototype);
		expect(present).toEqual([]);
	});

	it('the SDK exports no agentConnectionsSection', () => {
		expect(Object.keys(sdk).filter((name) => name === 'agentConnectionsSection')).toEqual([]);
		// The landing stays
		expect(sdk.CONNECTIONS_LANDING_SECTION).toBe('agent-connections:agents');
	});

	it('no source of the SDK declares a type only the choices and defaults used, or names isDefault, usedBy or pipelineKey', () => {
		const removed = /\bexport (?:interface|type) (CredentialUseKind|CredentialUsing|CredentialUseOption|CredentialUse|CredentialsOverview|CredentialUseChoice)\b|\b(isDefault|usedBy|pipelineKey)\b/;
		const root = path.join(__dirname, '..', 'src', 'client');
		const hits = sourcesUnder(root)
			.flatMap((file) => fs.readFileSync(file, 'utf-8').split(/\r?\n/).map((line, index) => ({ file: path.relative(root, file), line: index + 1, text: line })))
			.filter((entry) => removed.test(entry.text))
			.map((entry) => `${entry.file}:${entry.line}`);
		expect(hits).toEqual([]);
	});

	it('no source of the SDK names scopesLoaded or scopePatterns', () => {
		const removed = /\b(scopesLoaded|scopePatterns)\b/;
		const root = path.join(__dirname, '..', 'src', 'client');
		const hits = sourcesUnder(root)
			.flatMap((file) => fs.readFileSync(file, 'utf-8').split(/\r?\n/).map((line, index) => ({ file: path.relative(root, file), line: index + 1, text: line })))
			.filter((entry) => removed.test(entry.text))
			.map((entry) => `${entry.file}:${entry.line}`);
		expect(hits).toEqual([]);
	});
});

describe('a TASK_AUTH_REQUIRED refusal names each node and its connection', () => {
	const missing = [
		{ node: 'llm_1', title: 'Support assistant', type: 'anthropic', label: 'Anthropic', reason: 'no_connection_name', text: 'names no connection' },
		{ node: 'db_1', title: 'MySQL', type: 'mysql', label: 'MySQL', name: 'Sales DB', reason: 'connection_disabled', level: 'team', text: "Sales DB (your team's) is disabled" },
		{ node: 'db_2', title: 'Sales reports', type: 'mysql', label: 'MySQL', name: 'Sales DB', reason: 'not_allowed', level: 'user', credentialId: 'row-1', scopes: [{ field: 'database', value: 'hr' }], text: 'Sales DB (yours) does not allow hr' },
	];

	it('names each node by the title a person gave it, beside its id', () => {
		const e = new CommandException({ message: 'refused', code: 'TASK_AUTH_REQUIRED', missing });
		expect(e.missing?.map((entry) => [entry.node, entry.title])).toEqual([
			['llm_1', 'Support assistant'],
			['db_1', 'MySQL'],
			['db_2', 'Sales reports'],
		]);
	});

	it('keeps each scope shortfall that names its setting, with its value as given, and drops any other', () => {
		const e = new DAPException({
			message: 'refused',
			missing: [
				{
					node: 'db_2',
					type: 'mysql',
					label: 'MySQL',
					name: 'Sales DB',
					reason: 'not_allowed',
					scopes: [{ field: 'database', value: 'hr' }, 'write', { field: 7, value: 'x' }, { value: 'x' }, null, { field: 'size', value: null }, { field: 'buckets', value: ['a', 'b'] }],
					text: 'Sales DB (yours) does not allow hr',
				},
			],
		});
		expect(e.missing?.[0]?.scopes).toEqual([
			{ field: 'database', value: 'hr' },
			{ field: 'size', value: null },
			{ field: 'buckets', value: ['a', 'b'] },
		]);
	});

	it('exposes each entry with its label, name, reason and level, and no pipelineKey', () => {
		const e = new CommandException({ message: 'refused', code: 'TASK_AUTH_REQUIRED', missing, authUrl: 'https://h/?settings=agent-connections%3Aagents', pipelineKey: 'dev:p' });
		expect(e.missing).toEqual(missing);
		expect(e.authUrl).toBe('https://h/?settings=agent-connections%3Aagents');
		expect(Object.keys(e).filter((key) => key === 'pipelineKey')).toEqual([]);
		expect((e as unknown as Record<string, unknown>).pipelineKey).toBeUndefined();
	});

	it('drops an entry that is not the shape, and a level that is not one', () => {
		const e = new DAPException({
			message: 'refused',
			missing: [{ node: 'a', type: 'mysql', reason: 'name_not_found', text: 'x' }, { node: 'b', type: 'mysql', label: 'MySQL', name: 7, reason: 'name_not_found', level: 'galaxy', text: 'no MySQL connection called "B" is available to you' }],
		});
		expect(e.missing).toEqual([{ node: 'b', type: 'mysql', label: 'MySQL', reason: 'name_not_found', text: 'no MySQL connection called "B" is available to you' }]);
	});

	it('carries its reason beside an empty missing when no node is to blame, and none otherwise', () => {
		const reasonOf = (e: DAPException) => (e as unknown as Record<string, unknown>).reason;
		const left = new CommandException({ message: 'left', code: 'TASK_AUTH_REQUIRED', missing: [], reason: 'publisher_left' });
		expect([reasonOf(left), left.missing]).toEqual(['publisher_left', []]);
		// An own field, so it crosses a bus that copies own fields
		expect(Object.keys(left)).toContain('reason');
		expect(reasonOf(new CommandException({ message: 'refused', code: 'TASK_AUTH_REQUIRED', missing }))).toBeUndefined();
		expect(reasonOf(new DAPException({ message: 'boom', reason: 7 }))).toBeUndefined();
		expect(reasonOf(new DAPException({ message: 'boom', reason: '' }))).toBeUndefined();
	});
});

describe('the CLI prints which node needs which connection', () => {
	let errors: string[];
	let logs: string[];

	beforeEach(() => {
		errors = [];
		logs = [];
		jest.spyOn(console, 'error').mockImplementation((...args: unknown[]) => {
			errors.push(args.map(String).join(' '));
		});
		jest.spyOn(console, 'log').mockImplementation((...args: unknown[]) => {
			logs.push(args.map(String).join(' '));
		});
	});

	afterEach(() => {
		jest.clearAllTimers();
		jest.useRealTimers();
		jest.restoreAllMocks();
		process.exitCode = 0;
	});

	it('a refused start prints each missing entry\'s sentence by its node', async () => {
		jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask', 'setImmediate'] });
		jest.spyOn(process, 'exit').mockImplementation((() => undefined) as never);
		const refused = new CommandException({
			message: 'The pipeline cannot start',
			code: 'TASK_AUTH_REQUIRED',
			missing: [
				{ node: 'llm_1', type: 'anthropic', label: 'Anthropic', reason: 'no_connection_name', text: 'names no connection' },
				{ node: 'db_1', type: 'mysql', label: 'MySQL', name: 'Sales DB', reason: 'name_not_found', text: 'no MySQL connection called "Sales DB" is available to you' },
			],
		});
		await common.runCliCommand({}, async () => {
			throw refused;
		});
		expect(errors).toEqual(['Error: The pipeline cannot start', '  llm_1: names no connection', '  db_1: no MySQL connection called "Sales DB" is available to you']);
		expect(process.exitCode).toBe(1);
	});

	it('validate prints each node\'s connection sentence', async () => {
		const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'rocketride-connections-')), 'connections.pipe');
		const pipeline = { schema: 2, project_id: 'p', source: 'webhook_1', components: [{ id: 'webhook_1', provider: 'webhook', config: {} }] };
		fs.writeFileSync(file, JSON.stringify(pipeline));
		try {
			const credentials = [
				{ node: 'llm_1', title: 'Support assistant', type: 'anthropic', label: 'Anthropic', name: 'Anthropic', status: 'bound', level: 'org', connection: { id: 'row-1', name: 'Anthropic' } },
				{ node: 'db_1', title: 'MySQL', type: 'mysql', label: 'MySQL', name: null, status: 'unbound', reason: 'no_connection_name', message: 'names no connection' },
			];
			const fake = { validate: jest.fn(async () => ({ errors: [], warnings: [], credentials })), disconnect: jest.fn(async () => {}) };
			jest.spyOn(common, 'connectClient').mockImplementation(async () => fake as never);
			const code = await executeValidate([file], {}, new Output(undefined));
			expect(code).toBe(0);
			expect(logs).toContain('    connection: db_1: names no connection');
			expect(logs.filter((line) => line.includes('llm_1'))).toEqual([]);
		} finally {
			fs.rmSync(path.dirname(file), { recursive: true, force: true });
		}
	});
});
