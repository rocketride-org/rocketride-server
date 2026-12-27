import assert from 'node:assert/strict';
import { test } from 'node:test';

import { extractProfilerError, formatStatusLine } from '../src/profilerStatus';

test('extractProfilerError preserves the server refusal sentence', () => {
	const refusal = 'Profiling requires a private engine or sys.admin';
	assert.equal(extractProfilerError(new Error(refusal), 'fallback'), refusal);
	assert.equal(extractProfilerError({ message: refusal }, 'fallback'), refusal);
	assert.equal(extractProfilerError(refusal, 'fallback'), refusal);
	assert.equal(extractProfilerError(new Error('   '), 'fallback'), 'fallback');
	assert.equal(extractProfilerError(null, 'fallback'), 'fallback');
});

test('formatStatusLine returns empty string when status is cleared on a refused target', () => {
	assert.equal(formatStatusLine(null), '');
	assert.equal(
		formatStatusLine({ active: false, owner: null, session: null, runtime: null, has_report: true }),
		'Idle (report available)',
	);
	assert.equal(
		formatStatusLine({ active: true, owner: 'task:7', session: 's1', runtime: 1.25, has_report: false }),
		'Profiling "s1" (owned by task:7, 1.3s)',
	);
});
