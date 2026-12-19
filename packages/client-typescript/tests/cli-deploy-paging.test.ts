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
 * The `deploy` listings read every page, against a stubbed client: no server.
 *
 * The server serves a list a page at a time (50 rows unless asked, at most
 * 100 per page), so a listing that reads one page shows only the first rows
 * of a long trail. `history`, `list`, `versions` and `failures` each print
 * and return every row (the Python twin is `test_deploy_paging_cli.py`).
 */

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { Command } from 'commander';
import * as common from '../src/cli/common';
import { registerDeployCommands } from '../src/cli/commands/deploy';

type DeployClient = NonNullable<Awaited<ReturnType<typeof common.connectDeploy>>>;

/** Rows in every stubbed listing: more than two of the server's largest pages. */
const ROW_COUNT = 230;

let logs: string[];

beforeEach(() => {
	logs = [];
	// step: the forced exit of runCliCommand is a timer; fake it so it never ends the test process
	jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask', 'setImmediate'] });
	jest.spyOn(process, 'exit').mockImplementation((() => undefined) as never);
	jest.spyOn(console, 'log').mockImplementation((...args: unknown[]) => {
		logs.push(args.map(String).join(' '));
	});
	jest.spyOn(console, 'error').mockImplementation(() => {});
});

afterEach(() => {
	jest.clearAllTimers();
	jest.useRealTimers();
	jest.restoreAllMocks();
	process.exitCode = 0;
});

/**
 * One page of `rows` as the server's list API answers it: page 1 and 50
 * rows unless asked, never more than 100 rows a page.
 */
function serve<T>(rows: T[], params: { page?: number; pageSize?: number } = {}) {
	const pageSize = Math.min(100, Math.max(1, params.pageSize ?? 50));
	const page = Math.max(1, params.page ?? 1);
	return { rows: rows.slice((page - 1) * pageSize, page * pageSize), total: rows.length, page, pageSize };
}

/** A deploy client whose four listings each hold ROW_COUNT rows, served a page at a time. */
function stubClient() {
	const history = Array.from({ length: ROW_COUNT }, (_, i) => ({ seq: ROW_COUNT - i, at: 1700000000 + i, action: `action-${i}` }));
	const deployments = Array.from({ length: ROW_COUNT }, (_, i) => ({ projectId: `project-${i}`, version: 1, state: 'enabled' }));
	const versions = Array.from({ length: ROW_COUNT }, (_, i) => ({ version: ROW_COUNT - i, publishedAt: 1700000000 + i }));
	const failures = Array.from({ length: ROW_COUNT }, (_, i) => ({ at: 1700000000 + i, version: 1, data: { kind: 'exit', sentence: `failure-${i}` } }));
	const client = {
		deploy: {
			history: jest.fn(async (_project: string, params: { page?: number; pageSize?: number } = {}) => serve(history, params)),
			list: jest.fn(async (params: { page?: number; pageSize?: number } = {}) => serve(deployments, params)),
			versions: jest.fn(async (_project: string, params: { page?: number; pageSize?: number } = {}) => serve(versions, params)),
			failures: jest.fn(async (_project: string, params: { page?: number; pageSize?: number } = {}) => serve(failures, params)),
		},
	};
	jest.spyOn(common, 'connectDeploy').mockImplementation(async () => client as unknown as DeployClient);
	return client;
}

/** Run `rocketride deploy <args> --json` through commander and return the JSON result. */
async function deployJson(...args: string[]): Promise<Record<string, unknown>> {
	const program = new Command();
	registerDeployCommands(program);
	await program.parseAsync(['deploy', ...args, '--uri', 'https://deploy.test', '--apikey', 'k', '--json'], { from: 'user' });
	return JSON.parse(logs.join('\n'));
}

describe('deploy listings read every page', () => {
	it('history returns every row of a trail longer than one page', async () => {
		stubClient();
		const result = await deployJson('history', 'acme.docBrain');
		expect(process.exitCode).toBe(0);
		expect((result.history as unknown[]).length).toBe(ROW_COUNT);
		expect(result.total).toBe(ROW_COUNT);
	});

	it('history prints every row of a trail longer than one page', async () => {
		stubClient();
		const program = new Command();
		registerDeployCommands(program);
		await program.parseAsync(['deploy', 'history', 'acme.docBrain', '--uri', 'https://deploy.test', '--apikey', 'k'], { from: 'user' });
		expect(logs.filter((line) => / action-\d+/.test(line)).length).toBe(ROW_COUNT);
		expect(logs.join('\n')).toContain(`action-${ROW_COUNT - 1}`);
	});

	it('list, versions and failures return every row', async () => {
		stubClient();
		expect(((await deployJson('list')).deployments as unknown[]).length).toBe(ROW_COUNT);
		logs = [];
		expect(((await deployJson('versions', 'acme.docBrain')).versions as unknown[]).length).toBe(ROW_COUNT);
		logs = [];
		expect(((await deployJson('failures', 'acme.docBrain')).failures as unknown[]).length).toBe(ROW_COUNT);
	});

	it('passes the team scope on every page it reads', async () => {
		const client = stubClient();
		await deployJson('history', 'acme.docBrain', '--team', '@QA');
		expect(client.deploy.history.mock.calls.length).toBeGreaterThan(1);
		for (const [, params] of client.deploy.history.mock.calls) {
			expect((params as { teamId?: string }).teamId).toBe('@QA');
		}
	});
});
