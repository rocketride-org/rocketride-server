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
// APP PAGE — unit tests for the hidden preview's run recorder
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { RunRecorder } from './appPage';

/** A reply as the server sends it for one way a use or submit can end. */
type Reply = Record<string, unknown> & { token: string };

test("the hidden preview's recorder stops only the runs its calls created: a use or submit the server answered by restarting a run in place, or attaching to it, is never recorded, so never stopped", async () => {
	// step: the replies the server sends (task_server.start_task, cmd_submit._stamps): use carries reused and converged, submit converged only
	const replies: Record<string, Reply> = {
		'use-new': { token: 'use-new', reused: false, converged: 'started', ignored: [] },
		'use-restarted': { token: 'use-restarted', reused: true, converged: 'none', ignored: [] },
		'use-attached': { token: 'use-attached', reused: true, converged: 'none', ignored: ['pipeline'] },
		'submit-new': { token: 'submit-new', resolved: '@me', converged: 'started', ignored: [] },
		'submit-restarted': { token: 'submit-restarted', resolved: '@me', converged: 'none', ignored: [] },
	};
	class AppClient {
		async use(token: string): Promise<Reply> {
			return replies[token];
		}
		async submit(token: string): Promise<Reply> {
			return replies[token];
		}
	}
	const stopped: string[] = [];
	const preview = { terminate: async (token: string) => void stopped.push(token) };
	const builder = { terminate: async (token: string) => void stopped.push(`builder:${token}`) };
	const win = { __rrShellDev: { getShareScope: () => ({ rocketride: { RocketRideClient: AppClient }, shell: { getClient: () => preview } }) } } as unknown as Window;

	const runs = new RunRecorder();
	runs.watch(win);
	const app = new AppClient();
	for (const token of ['use-new', 'use-restarted', 'use-attached']) assert.equal(await app.use(token), replies[token], 'the app gets the reply it always did');
	for (const token of ['submit-new', 'submit-restarted']) await app.submit(token);
	await runs.stopAll(win, builder, 1_000);
	assert.deepEqual(stopped.sort(), ['submit-new', 'use-new']);
});
