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
// PLAY OPTIONS — unit tests for what a builder Play sends from the settings
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as play from './playOptions';
import { playOptions } from './playOptions';

/** The settings key of each pipeline-builder setting a Play reads. */
const KEY = {
	trace: 'rocketride.pipeBuilder.pipelineTraceLevel',
	ttl: 'rocketride.pipeBuilder.pipelineTTL',
	args: 'rocketride.pipeBuilder.taskArguments',
	debug: 'rocketride.pipeBuilder.pipelineDebugOutput',
};

test('a Play with no settings sends the full trace level, the isolation alone, and no ttl', () => {
	assert.deepEqual(playOptions({}), { pipelineTraceLevel: 'full', args: ['--isolated'] });
	assert.equal(playOptions({ [KEY.trace]: 'loud' }).pipelineTraceLevel, 'full', 'a value the server does not know is the default');
});

test('a Play sends the task arguments, the debug output and the ttl the settings name, then the isolation', () => {
	assert.deepEqual(playOptions({ [KEY.trace]: 'summary', [KEY.ttl]: 3600, [KEY.args]: '  --path="C:\\Program Files\\x"  ', [KEY.debug]: true }), {
		pipelineTraceLevel: 'summary',
		args: ['--path="C:\\Program Files\\x"', '--trace=debugOut', '--isolated'],
		ttl: 3600,
	});
	assert.deepEqual(playOptions({ [KEY.debug]: true }).args, ['--trace=debugOut', '--isolated'], 'the debug output alone');
	assert.deepEqual(playOptions({ [KEY.args]: '--trace=all', [KEY.debug]: true }).args, ['--trace=all', '--isolated'], 'a trace the task arguments name wins over the debug output');
	assert.equal(playOptions({ [KEY.ttl]: 0 }).ttl, 0, 'a ttl of 0 (run until stopped) is sent');
	assert.equal('ttl' in playOptions({ [KEY.ttl]: 'soon' }), false, 'a ttl that is not a number is not sent');
});

test('a Play of unsaved changes saves and runs, asking nothing; a pipeline never saved asks where, then runs', () => {
	const saveOf = (play as { playSaveOf?: (isDirty: boolean, isNew: boolean) => string }).playSaveOf;
	assert.equal(saveOf?.(false, false), 'run', 'saved: it runs');
	assert.equal(saveOf?.(true, false), 'save', 'changed: it saves, then runs');
	assert.equal(saveOf?.(true, true), 'saveAs', 'never saved: Save and run asks where');
	assert.equal(saveOf?.(false, true), 'run', 'nothing changed: it runs what it holds');
});
