// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

import test from 'node:test';
import assert from 'node:assert/strict';

import { defaultStoreBlock, pipeReadmeStub } from 'rocketride';
import { decidePipeFile, emptyPipelineSkeleton, readPipeProjectId, starterReadme, withProjectId, withStoreBlock } from '../shared/util/pipeFileDecision';
import type { PipeFileEvent } from '../shared/util/pipeFileDecision';

const FILE = '/ws/pipelines/a.pipe';
const ID_A = '11111111-1111-4111-8111-111111111111';
const ID_B = '22222222-2222-4222-8222-222222222222';

/** A minimal pipeline file, with or without a project_id (an id-bearing one carries the store block a saved pipe has). */
function pipe(projectId?: string): string {
	return JSON.stringify(projectId === undefined ? { schema: 2, components: [] } : { schema: 2, components: [], project_id: projectId, store: defaultStoreBlock() }, null, 2);
}

function decide(text: string, event: PipeFileEvent = 'created', settled = false) {
	return decidePipeFile({ event, filePath: FILE, text, settled });
}

// --- empty reads: the "once emptied a file" half of #2466 ------------------

test('an empty read on a changed file never writes', () => {
	for (const text of ['', '   ', '\n\t\n']) {
		assert.deepEqual(decide(text, 'changed'), { kind: 'leave', reason: 'empty' });
	}
});

test('an empty read on a created file is re-checked before anything is written', () => {
	assert.deepEqual(decide(''), { kind: 'confirm-empty' });
});

test('a created file that is still empty after settling gets the skeleton', () => {
	assert.deepEqual(decide('', 'created', true), { kind: 'seed-empty' });
});

test('a created file that filled in while settling is judged on its content', () => {
	assert.deepEqual(decide(pipe(ID_A), 'created', true), { kind: 'leave', reason: 'id-ok' });
	assert.deepEqual(decide(pipe(), 'created', true), { kind: 'assign-id' });
});

// --- own id: the "silently rewrites project_id" half of #2466 ---------------





// --- missing id ----------------------------------------------------------------

test('a pipeline with no usable project_id still gets one', () => {
	const texts = [pipe(), JSON.stringify({ schema: 2, components: [], project_id: '' }), JSON.stringify({ schema: 2, components: [], project_id: '  ' }), JSON.stringify({ schema: 2, components: [], project_id: 42 })];
	for (const text of texts) {
		assert.deepEqual(decide(text, 'created'), { kind: 'assign-id' });
		assert.deepEqual(decide(text, 'changed'), { kind: 'assign-id' });
	}
});

test('the wrapped { pipeline: ... } shape is handled like the bare one', () => {
	const wrapped = JSON.stringify({ pipeline: { schema: 2, components: [], project_id: ID_A, store: defaultStoreBlock() } });
	assert.deepEqual(decide(wrapped), { kind: 'leave', reason: 'id-ok' });
	assert.deepEqual(decide(JSON.stringify({ pipeline: { schema: 2, components: [] } })), { kind: 'assign-id' });
});

// --- missing store block -------------------------------------------------------

test('the watcher leaves a pipe without a store block; a save stamps the default one', () => {
	const bare = JSON.stringify({ schema: 2, components: [], project_id: ID_A });
	// A file that appears or changes on disk (checkout, pull, another tool) is never rewritten
	assert.deepEqual(decide(bare, 'changed'), { kind: 'leave', reason: 'id-ok' });
	assert.deepEqual(decide(JSON.stringify({ pipeline: { schema: 2, components: [], project_id: ID_A } })), { kind: 'leave', reason: 'id-ok' });
	const stamped = withStoreBlock(bare + '\n');
	assert.ok(stamped?.endsWith('\n'));
	assert.deepEqual(JSON.parse(stamped ?? '').store, defaultStoreBlock());
	// idempotent: a file with a block is returned as it is
	assert.equal(withStoreBlock(stamped ?? ''), stamped);
	assert.equal(withStoreBlock('[]'), undefined);
});

// --- not a pipeline ------------------------------------------------------------

test('invalid JSON and non-pipeline JSON are left alone', () => {
	assert.deepEqual(decide('{ not json'), { kind: 'leave', reason: 'invalid-json' });
	assert.deepEqual(decide('[]'), { kind: 'leave', reason: 'not-a-pipeline' });
	assert.deepEqual(decide('{"name":"x"}'), { kind: 'leave', reason: 'not-a-pipeline' });
	assert.deepEqual(decide('{"components":{}}'), { kind: 'leave', reason: 'not-a-pipeline' });
});

// --- readPipeProjectId ---------------------------------------------------------

test('readPipeProjectId tells an id, no id, and not a pipeline apart', () => {
	assert.equal(readPipeProjectId(pipe(ID_A)), ID_A);
	assert.equal(readPipeProjectId(pipe()), null);
	assert.equal(readPipeProjectId('nope'), undefined);
});

// --- withProjectId: the write keeps the user's formatting ------------------

test("replacing an existing id keeps the file's formatting", () => {
	const compact = `{ "schema": 2, "components": [ { "id": "chat_1" } ],\n  "project_id":   "${ID_A}", "version": 1 }\n`;
	const out = withProjectId(compact, ID_B);
	assert.equal(out, compact.replace(ID_A, ID_B));
	assert.equal(JSON.parse(out ?? '').project_id, ID_B);
});

test('adding a missing id re-serialises with the id present', () => {
	const out = withProjectId(pipe(), ID_B);
	assert.deepEqual(JSON.parse(out ?? ''), { schema: 2, components: [], project_id: ID_B });
});

test('a trailing newline survives a re-serialisation', () => {
	assert.ok(withProjectId(`${pipe()}\n`, ID_B)?.endsWith('}\n'));
	assert.ok(withProjectId(pipe(), ID_B)?.endsWith('}'));
});

test('a second project_id string in the file falls back to a full re-serialisation', () => {
	const text = JSON.stringify({ schema: 2, components: [{ config: { project_id: 'x' } }], project_id: ID_A });
	const out = JSON.parse(withProjectId(text, ID_B) ?? '');
	assert.equal(out.project_id, ID_B);
	assert.equal(out.components[0].config.project_id, 'x');
});

test('a lone project_id string that is not the target falls back as well', () => {
	// JSON allows the key to be escaped, so the parsed target id can exist
	// without a literal "project_id" in the text. The only literal match
	// here is the nested one; swapping it would change the wrong value.
	const text = `{"schema": 2, "components":[{"config":{"project_id":"x"}}],"project\\u005fid":"${ID_A}"}`;
	assert.equal(readPipeProjectId(text), ID_A);
	const out = JSON.parse(withProjectId(text, ID_B) ?? '');
	assert.equal(out.project_id, ID_B);
	assert.equal(out.components[0].config.project_id, 'x');
});

test('a nested id matching an escaped pipeline id is not replaced', () => {
	const bare = `{"schema": 2, "components":[{"config":{"project_id":"${ID_A}"}}],"project\\u005fid":"${ID_A}"}`;
	for (const text of [bare, `{"pipeline":${bare}}`]) {
		const root = JSON.parse(withProjectId(text, ID_B) ?? '');
		const pipeline = root.pipeline ?? root;
		assert.equal(pipeline.project_id, ID_B);
		assert.equal(pipeline.components[0].config.project_id, ID_A);
	}
});

test('the wrapped shape gets its id on the inner pipeline object', () => {
	const out = JSON.parse(withProjectId(JSON.stringify({ pipeline: { schema: 2, components: [] } }), ID_B) ?? '');
	assert.equal(out.pipeline.project_id, ID_B);
	assert.equal(out.project_id, undefined);
});

test('withProjectId refuses text that is not a pipeline', () => {
	assert.equal(withProjectId('{ nope', ID_B), undefined);
	assert.equal(withProjectId('{"name":"x"}', ID_B), undefined);
});

test('the skeleton is a valid empty pipeline carrying the id and the default store block', () => {
	assert.deepEqual(JSON.parse(emptyPipelineSkeleton(ID_A)), { schema: 2, project_id: ID_A, store: defaultStoreBlock(), components: [] });
});

test('the starter README is the file the default block names, titled by the pipeline name or the file stem', () => {
	// The skeleton has no name yet: the file stem titles the README
	const unnamed = starterReadme(emptyPipelineSkeleton(ID_A), 'invoices');
	assert.equal(unnamed?.relPath, 'README.md');
	assert.equal(unnamed?.content, pipeReadmeStub('invoices'));
	// A named pipeline is titled by its name, bare or wrapped in { pipeline: ... }
	assert.equal(starterReadme('{"schema": 2, "name":"Doc brain","components":[]}', 'docBrain')?.content, pipeReadmeStub('Doc brain'));
	assert.equal(starterReadme('{"pipeline":{"schema": 2, "name":"Doc brain","components":[]}}', 'docBrain')?.content, pipeReadmeStub('Doc brain'));
	assert.equal(starterReadme('{"schema": 2, "name":"  ","components":[]}', 'docBrain')?.content, pipeReadmeStub('docBrain'));
});

test('no starter README for text that is not a pipeline', () => {
	assert.equal(starterReadme('{ nope', 'x'), undefined);
	assert.equal(starterReadme('{"name":"x"}', 'x'), undefined);
});

// --- Short ids: the file's name is the id; a dotted id is refused (plan §2.1, B5) ---

test('a dotted project_id is an address, not a short id: refused, never rewritten', () => {
	const decision = decidePipeFile({ event: 'changed', filePath: '/w/pipelines/docBrain/docBrain.pipe', text: '{"schema": 2, "project_id":"acme.docBrain","components":[]}' });
	assert.deepEqual(decision, { kind: 'refuse-dotted', projectId: 'acme.docBrain' });
});

test('a GUID id and a short id both pass the grammar', () => {
	for (const id of ['00000000-0000-0000-0000-000000000000', 'docBrain', 'doc-brain_2']) {
		const decision = decidePipeFile({ event: 'changed', filePath: '/w/a.pipe', text: pipe(id) });
		assert.deepEqual(decision, { kind: 'leave', reason: 'id-ok' }, id);
	}
});
