import assert from 'node:assert/strict';
import { test } from 'node:test';

import { extractEventToken, formatMonitorError } from '../src/format';

test('extractEventToken prefers top-level token, then body.controlId, then address/taskId/id', () => {
	assert.equal(extractEventToken({ token: 'top-tok', body: { controlId: '=control/abc' } }), 'top-tok');
	assert.equal(extractEventToken({ body: { controlId: '=control/abc', address: 'dev.p.src' } }), '=control/abc');
	assert.equal(extractEventToken({ body: { token: 'body-tok' } }), 'body-tok');
	assert.equal(extractEventToken({ body: { address: 'dev.p.src' } }), 'dev.p.src');
	assert.equal(extractEventToken({ body: { taskId: 'task-1' } }), 'task-1');
	assert.equal(extractEventToken({ body: { __id: 'dev.p.snap' } }), 'dev.p.snap');
	assert.equal(extractEventToken({ id: 'dev.p.src', body: {} }), 'dev.p.src');
	assert.equal(extractEventToken({ body: { __id: '', action: 'running', tasks: [] } }), '');
});

test('formatMonitorError extracts server refusal text from Error, object, or string', () => {
	assert.equal(formatMonitorError(new Error('OPS and DASHBOARD subscriptions require sys.admin')), 'OPS and DASHBOARD subscriptions require sys.admin');
	assert.equal(formatMonitorError({ message: 'Access denied: not your control, or it no longer exists' }), 'Access denied: not your control, or it no longer exists');
	assert.equal(formatMonitorError("Address 'abc' is not developerId.pipelineId"), "Address 'abc' is not developerId.pipelineId");
	assert.equal(formatMonitorError(null), 'Failed to start monitoring');
});
