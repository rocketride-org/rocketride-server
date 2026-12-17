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
 * The CLI's `.env` loader fills a variable the environment leaves unset, and a connection setting it leaves
 * blank, never one it sets to a value. Any other blank variable stands: an empty value can be the setting.
 * Twin of the Python `load_dot_env` (client-common).
 */

import { afterEach, beforeEach, it as test } from '@jest/globals';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { loadDotEnv } from '../src/cli/env';

/** The variables each test sets, put back as they were afterwards. */
const NAMES = ['ROCKETRIDE_APIKEY', 'ROCKETRIDE_URI', 'ROCKETRIDE_DEPLOY_URI', 'ROCKETRIDE_DEPLOY_APIKEY', 'HTTPS_PROXY', 'ROCKETRIDE_OTHER'];
let saved: Record<string, string | undefined> = {};
let dir = '';

beforeEach(() => {
	// A workspace whose .env names both variables
	saved = Object.fromEntries(NAMES.map((name) => [name, process.env[name]]));
	dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-dotenv-'));
	fs.writeFileSync(path.join(dir, '.env'), 'ROCKETRIDE_APIKEY=from-dotenv\nROCKETRIDE_URI=http://file:1\n', 'utf-8');
});

afterEach(() => {
	// Restore the process environment and drop the workspace
	for (const name of NAMES) {
		if (saved[name] === undefined) delete process.env[name];
		else process.env[name] = saved[name];
	}
	fs.rmSync(dir, { recursive: true, force: true });
});

test.each(['', '  ', '\r\n'])('a variable set to %j is filled from the .env', (blank) => {
	process.env.ROCKETRIDE_APIKEY = blank;
	process.env.ROCKETRIDE_URI = 'http://process:2';
	loadDotEnv(dir);
	assert.equal(process.env.ROCKETRIDE_APIKEY, 'from-dotenv');
	assert.equal(process.env.ROCKETRIDE_URI, 'http://process:2');
});

test('an unset variable is filled from the .env', () => {
	delete process.env.ROCKETRIDE_APIKEY;
	delete process.env.ROCKETRIDE_URI;
	loadDotEnv(dir);
	assert.equal(process.env.ROCKETRIDE_APIKEY, 'from-dotenv');
	assert.equal(process.env.ROCKETRIDE_URI, 'http://file:1');
});

test.each(['ROCKETRIDE_DEPLOY_URI', 'ROCKETRIDE_DEPLOY_APIKEY'])('a blank %s is filled from the .env', (name) => {
	// The deploy pair is a connection setting too: blank is unset
	fs.writeFileSync(path.join(dir, '.env'), `${name}=from-dotenv\n`, 'utf-8');
	process.env[name] = ' ';
	loadDotEnv(dir);
	assert.equal(process.env[name], 'from-dotenv');
});

test.each([
	['HTTPS_PROXY', ''],
	['HTTPS_PROXY', '  '],
	['ROCKETRIDE_OTHER', ''],
])('a blank %s that is no connection setting stands over the .env (%j)', (name, blank) => {
	// An empty value can be the setting itself (a blank proxy is no proxy)
	fs.writeFileSync(path.join(dir, '.env'), `${name}=from-dotenv\n`, 'utf-8');
	process.env[name] = blank;
	loadDotEnv(dir);
	assert.equal(process.env[name], blank);
});
