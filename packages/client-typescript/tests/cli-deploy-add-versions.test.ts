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
 * `rocketride deploy add --deploy-to` and `deploy versions` say what the
 * server answered (the Python twin is `test_deploy_add_versions_cli.py`).
 */

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { Command } from 'commander';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import * as common from '../src/cli/common';
import { registerDeployCommands } from '../src/cli/commands/deploy';

type DeployClient = NonNullable<Awaited<ReturnType<typeof common.connectDeploy>>>;

const ARTIFACT = { projectId: 'acme.docBrain', version: 3, kind: 'pipe', state: 'ready' };
const NOTHING = 'Deploying activates nothing - publish a rung to serve it.';
const row = (state = 'enabled') => ({ teamId: '=team/team-1', handle: '@QA', projectId: 'acme.docBrain', version: 3, state });

let logs: string[];
let dir: string;
let file: string;

beforeEach(() => {
	logs = [];
	dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-deploy-add-'));
	file = path.join(dir, 'doc.pipe');
	fs.writeFileSync(file, '{}');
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
	fs.rmSync(dir, { recursive: true, force: true });
	process.exitCode = 0;
});

/** Run `rocketride deploy <args>` with a client whose deploy namespace is `deploy`; what it printed. */
async function run(deploy: Record<string, unknown>, ...args: string[]): Promise<string> {
	logs = [];
	jest.spyOn(common, 'connectDeploy').mockImplementation(async () => ({ deploy }) as unknown as DeployClient);
	const program = new Command();
	registerDeployCommands(program);
	await program.parseAsync(['deploy', ...args, '--uri', 'https://deploy.test', '--apikey', 'k'], { from: 'user' });
	return logs.join('\n');
}

/** A deploy namespace that answers an add with `reply`. */
const adds = (reply: unknown) => ({ addPipe: async () => reply, add: async () => reply });

describe('rocketride deploy add', () => {
	it.each(['pipe', 'node'])('says where a %s version is live after --deploy-to', async (kind) => {
		const out = await run(adds({ artifact: ARTIFACT, deployment: row() }), 'add', file, '--kind', kind, '--deploy-to', '@QA');
		expect(out).toContain('Published to @QA: v3 is live there.');
		expect(out).not.toContain(NOTHING);
	});

	it.each(['disabled', 'errored'])('does not say live for a publication that is %s', async (state) => {
		const out = await run(adds({ artifact: ARTIFACT, deployment: row(state) }), 'add', file, '--deploy-to', '@QA');
		expect(out).toContain(`@QA now points to v3, but it is ${state}, so nothing serves it.`);
		expect(out).not.toMatch(/live|activates nothing/);
	});

	it('claims nothing about a publication with no state', async () => {
		const out = await run(adds({ artifact: ARTIFACT, deployment: { ...row(), state: undefined } }), 'add', file, '--deploy-to', '@QA');
		expect(out.split('\n')).toContain('@QA now points to v3.');
		expect(out).not.toMatch(/live|activates nothing/);
	});

	it('returns the deployment in --json', async () => {
		const out = await run(adds({ artifact: ARTIFACT, deployment: row() }), 'add', file, '--deploy-to', '@QA', '--json');
		expect(JSON.parse(out)).toEqual({ projectId: 'acme.docBrain', version: 3, deployment: { ...row(), teamName: '@QA' } });
	});

	it('is as it was without --deploy-to', async () => {
		const reply = { artifact: ARTIFACT, orgId: 'org-1' };
		expect(await run(adds(reply), 'add', file)).toContain(NOTHING);
		expect(JSON.parse(await run(adds(reply), 'add', file, '--json'))).toEqual({ projectId: 'acme.docBrain', version: 3 });
	});

	it('prints no success when the server refused the deploy', async () => {
		const refused = {
			addPipe: async () => {
				throw new Error('version 3 is not approved');
			},
		};
		const out = await run(refused, 'add', file, '--deploy-to', '@public');
		expect(process.exitCode).toBe(1);
		expect(out).not.toMatch(/live|Deployed/);
	});
});

describe('rocketride deploy versions', () => {
	const serve = (rows: unknown[]) => ({ versions: async () => ({ rows, total: rows.length, page: 1, pageSize: 50 }) });

	it('shows every state', async () => {
		const states = ['failed', 'ready', 'private', 'submit', 'rejected'];
		const rows = states.map((state, i) => ({ version: 5 - i, publishedAt: 1700000000, state, comment: 'v2 parse' }));
		const lines = (await run(serve(rows), 'versions', 'acme.docBrain')).split('\n').filter((line) => line.startsWith('v'));
		expect(lines.map((line) => line.split('  ')[2])).toEqual(states);
		expect(lines.every((line) => line.endsWith('  v2 parse'))).toBe(true);
		expect(JSON.parse(await run(serve(rows), 'versions', 'acme.docBrain', '--json'))).toEqual({ versions: rows, total: 5 });
	});

	it('prints no placeholder for a version with no state', async () => {
		const out = await run(serve([{ version: 1, publishedAt: 1700000000 }]), 'versions', 'acme.docBrain');
		expect(out.split('\n')).toContain('v1  2023-11-14T22:13:20Z');
		// Nor anywhere else in what it prints
		expect(out).not.toContain('undefined');
	});
});
