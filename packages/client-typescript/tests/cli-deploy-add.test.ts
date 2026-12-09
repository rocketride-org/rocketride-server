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
 * `rocketride deploy add` against a stubbed client — no server. The publish
 * reply may carry `conversion` notices (a pipeline saved in an older format
 * was converted). The CLI prints them for a person and returns them in the
 * machine result, because --json prints no lines.
 */

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { Command } from 'commander';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import * as common from '../src/cli/common';
import { registerDeployCommands } from '../src/cli/commands/deploy';

type DeployClient = NonNullable<Awaited<ReturnType<typeof common.connectDeploy>>>;

const ARTIFACT = { projectId: 'acme.docBrain', version: 4, name: 'Doc Brain' };
const NOTICES = [{ id: 'n1', message: 'N1 had sealed settings the published version is frozen without' }];

let dir: string;
let pipe: string;
let logs: string[];
const exitCode = process.exitCode;

beforeEach(() => {
	dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-cli-deploy-add-'));
	pipe = path.join(dir, 'docBrain.pipe');
	fs.writeFileSync(pipe, '{}');
	logs = [];
	jest.spyOn(console, 'log').mockImplementation((...args: unknown[]) => {
		logs.push(args.map(String).join(' '));
	});
	jest.spyOn(console, 'error').mockImplementation(() => undefined);
});

afterEach(() => {
	jest.restoreAllMocks();
	process.exitCode = exitCode;
	fs.rmSync(dir, { recursive: true, force: true });
});

/** Stubs `connectDeploy` with a client whose addPipe answers `reply`, then runs `deploy add` through the real option parse. */
async function runAdd(reply: Record<string, unknown>, extra: string[]): Promise<void> {
	const client = { deploy: { addPipe: jest.fn(async (..._args: unknown[]) => reply) } };
	jest.spyOn(common, 'connectDeploy').mockImplementation(async () => client as unknown as DeployClient);
	const program = new Command();
	registerDeployCommands(program);
	await program.parseAsync(['node', 'rocketride', 'deploy', 'add', pipe, '--uri', 'https://deploy.test', '--apikey', 'k', ...extra]);
}

describe('rocketride deploy add conversion notices', () => {
	it('prints the notices for a person', async () => {
		await runAdd({ artifact: ARTIFACT, conversion: NOTICES }, []);
		const text = logs.join('\n');
		expect(text).toContain('Conversion notices:');
		expect(text).toContain(NOTICES[0].message);
	});

	it('returns the notices in the --json result', async () => {
		await runAdd({ artifact: ARTIFACT, conversion: NOTICES }, ['--json']);
		const result = JSON.parse(logs.join('\n'));
		expect(result.conversion).toEqual(NOTICES);
		expect(result.version).toBe(4);
	});

	it('leaves conversion out of the --json result when nothing was converted', async () => {
		await runAdd({ artifact: ARTIFACT }, ['--json']);
		expect(JSON.parse(logs.join('\n'))).not.toHaveProperty('conversion');
	});
});
