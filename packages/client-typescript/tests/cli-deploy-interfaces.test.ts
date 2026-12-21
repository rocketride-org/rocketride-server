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
 * `deploy interfaces` says which team answered by its handle, against a
 * stubbed client: no server (the Python twin is `test_deploy_interfaces_cli.py`).
 *
 * It printed `@team` and the team's id, two words that are no place anyone
 * can write.
 */

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { Command } from 'commander';
import * as common from '../src/cli/common';
import { registerDeployCommands } from '../src/cli/commands/deploy';

type DeployClient = NonNullable<Awaited<ReturnType<typeof common.connectDeploy>>>;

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

/** Run `rocketride deploy interfaces acme.docBrain` for one server answer and return what it printed. */
async function printed(answer: Record<string, unknown>, ...flags: string[]): Promise<string> {
	jest.spyOn(common, 'connectDeploy').mockImplementation(async () => ({ interfaces: async () => answer }) as unknown as DeployClient);
	const program = new Command();
	registerDeployCommands(program);
	await program.parseAsync(['deploy', 'interfaces', 'acme.docBrain', '--uri', 'https://deploy.test', '--apikey', 'k', ...flags], { from: 'user' });
	return logs.join('\n');
}

/** An interfaces answer of version 1 with no callable node. */
const answer = (fields: Record<string, unknown>) => ({ address: 'acme.docBrain', version: 1, interfaces: {}, ...fields });

describe('deploy interfaces names who answered', () => {
	it.each([
		[{ rung: 'team', teamId: '=team/4f1c', handle: '@Development' }, 'acme.docBrain  v1  @Development'],
		// A team the reader cannot name
		[{ rung: 'team', teamId: '=team/4f1c', handle: '=team/4f1c' }, 'acme.docBrain  v1  =team/4f1c'],
		// A server that sends no handle: its teamId as it came
		[{ rung: 'team', teamId: '4f1c' }, 'acme.docBrain  v1  4f1c'],
		[{ rung: 'me' }, 'acme.docBrain  v1  @me'],
		[{ rung: 'spec', version: null }, 'acme.docBrain  (your run)  @spec'],
	])('%j', async (fields, line) => {
		expect((await printed(answer(fields))).split('\n')[0]).toBe(line);
	});

	it('--json is the answer of the server', async () => {
		const sent = answer({ rung: 'team', teamId: '=team/4f1c', handle: '@Development' });
		expect(JSON.parse(await printed(sent, '--json'))).toMatchObject(sent);
	});
});
