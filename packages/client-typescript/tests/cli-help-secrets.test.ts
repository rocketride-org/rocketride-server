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
 * `--help` never prints the value of an option read from the environment.
 *
 * The connection options take their defaults from ROCKETRIDE_URI /
 * ROCKETRIDE_APIKEY / ROCKETRIDE_DEPLOY_* and the task options from
 * ROCKETRIDE_PIPELINE / ROCKETRIDE_TOKEN; help names the variable, and a
 * command run without the flag still gets the variable's value.
 */

import { afterEach, beforeEach, describe, expect, it } from '@jest/globals';
import { Command } from 'commander';
import { registerAuthCommands } from '../src/cli/commands/auth';
import { registerTaskCommands } from '../src/cli/commands/tasks';
import { registerValidateCommands } from '../src/cli/commands/validate';
import { registerStoreCommands } from '../src/cli/commands/store';
import { registerAppCommands } from '../src/cli/commands/app';
import { registerPipeCommands } from '../src/cli/commands/pipe';
import { registerDeployCommands } from '../src/cli/commands/deploy';
import { registerProfileCommands } from '../src/cli/commands/profile';

/** Every variable an option default reads, each with a value help must never show. */
const SECRETS: Record<string, string> = {
	ROCKETRIDE_URI: 'https://dev-user:dev-password@dev.example.test',
	ROCKETRIDE_APIKEY: 'dev-apikey-secret-value',
	ROCKETRIDE_DEPLOY_URI: 'https://deploy-user:deploy-password@deploy.example.test',
	ROCKETRIDE_DEPLOY_APIKEY: 'deploy-apikey-secret-value',
	ROCKETRIDE_TOKEN: 'task-token-secret-value',
	ROCKETRIDE_PIPELINE: 'pipelines/secret-path.pipe',
};

let saved: Record<string, string | undefined>;

beforeEach(() => {
	// step: the defaults are read when the commands register, so the variables are set first
	saved = {};
	for (const [key, value] of Object.entries(SECRETS)) {
		saved[key] = process.env[key];
		process.env[key] = value;
	}
});

afterEach(() => {
	// step: put the runner's environment back as it was
	for (const [key, value] of Object.entries(saved)) {
		if (value === undefined) delete process.env[key];
		else process.env[key] = value;
	}
});

/** The program as the CLI builds it, every command group registered. */
function program(): Command {
	const root = new Command();
	root.name('rocketride');
	registerAuthCommands(root);
	registerTaskCommands(root);
	registerValidateCommands(root);
	registerStoreCommands(root);
	registerAppCommands(root);
	registerPipeCommands(root);
	registerDeployCommands(root);
	registerProfileCommands(root);
	return root;
}

/** Every command under `command`, itself included. */
function allCommands(command: Command): Command[] {
	return [command, ...command.commands.flatMap((child) => allCommands(child as Command))];
}

describe('--help and environment defaults', () => {
	it('shows no value read from the environment in any command help', () => {
		const leaks: string[] = [];
		for (const command of allCommands(program())) {
			const help = command.helpInformation();
			for (const [key, value] of Object.entries(SECRETS)) {
				if (help.includes(value)) leaks.push(`${command.name()}: ${key}`);
			}
		}
		expect(leaks).toEqual([]);
	});

	it('names the variable an option defaults to', () => {
		const start = program().commands.find((command) => command.name() === 'start') as Command;
		const help = start.helpInformation();
		expect(help).toContain('$ROCKETRIDE_APIKEY');
		expect(help).toContain('$ROCKETRIDE_URI');
	});

	it('still gives a command run without the flag the variable value', () => {
		const root = program();
		const stop = root.commands.find((command) => command.name() === 'stop') as Command;
		// step: parse the options only; the action would connect
		stop.parseOptions([]);
		expect(stop.opts().apikey).toBe(SECRETS.ROCKETRIDE_APIKEY);
		expect(stop.opts().uri).toBe(SECRETS.ROCKETRIDE_URI);
		expect(stop.opts().token).toBe(SECRETS.ROCKETRIDE_TOKEN);
	});
});
