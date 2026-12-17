// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for which sources take a schedule and a run-now: the kind
 * comes from the service's declared `sourceKind` (a scan when none), a
 * request source shows no schedule or run-now, a schedule stored on one can
 * only be cleared, and a listener's schedule needs a run window. Run via
 * `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { DEFAULT_SOURCE_KIND, LISTENER_WINDOW_NOTE, REQUEST_SOURCE_PILL_NOTE, REQUEST_SOURCE_TEXT, scheduleControlsOf, scheduleEditorRulesOf, scheduleSaveProblem, sourceKindIn, sourceKindOf, takesRunNow } from './sourceKind';

describe('sourceKindOf', () => {
	it('reads the declared kind', () => {
		assert.equal(sourceKindOf({ sourceKind: 'request' }), 'request');
		assert.equal(sourceKindOf({ sourceKind: 'listener' }), 'listener');
		assert.equal(sourceKindOf({ sourceKind: 'scan' }), 'scan');
	});

	it('is a scan for a service that declares none, an unknown value, or no service', () => {
		assert.equal(DEFAULT_SOURCE_KIND, 'scan');
		assert.equal(sourceKindOf({ title: 'Custom' }), 'scan');
		assert.equal(sourceKindOf({ sourceKind: 'listen' }), 'scan');
		assert.equal(sourceKindOf(undefined), 'scan');
		assert.equal(sourceKindOf(null), 'scan');
	});
});

describe('sourceKindIn', () => {
	const services = { 'rocketride.webhook': { sourceKind: 'request' }, 'rocketride.telegram': { sourceKind: 'listener' }, 'rocketride.filesys': {} };
	const pipeline = {
		schema: 2,
		components: [
			{ id: 'webhook_1', provider: 'rocketride.webhook' },
			{ id: 'telegram_1', provider: 'rocketride.telegram' },
			{ id: 'files_1', provider: 'rocketride.filesys' },
			{ id: 'custom_1', provider: 'not_in_catalog' },
		],
	};

	it('reads the kind of the source component\'s provider', () => {
		assert.equal(sourceKindIn(pipeline, 'webhook_1', services), 'request');
		assert.equal(sourceKindIn(pipeline, 'telegram_1', services), 'listener');
		assert.equal(sourceKindIn(pipeline, 'files_1', services), 'scan');
	});

	it('is a scan for a provider the catalog does not know, or with no catalog', () => {
		assert.equal(sourceKindIn(pipeline, 'custom_1', services), 'scan');
		assert.equal(sourceKindIn(pipeline, 'webhook_1', undefined), 'scan');
	});

	it('is unknown when the pipeline holds no such component', () => {
		assert.equal(sourceKindIn(pipeline, 'gone_1', services), undefined);
		assert.equal(sourceKindIn({}, 'webhook_1', services), undefined);
		assert.equal(sourceKindIn(null, 'webhook_1', services), undefined);
	});
});

describe('takesRunNow', () => {
	it('is refused only for a request source', () => {
		assert.equal(takesRunNow('request'), false);
		assert.equal(takesRunNow('listener'), true);
		assert.equal(takesRunNow('scan'), true);
		assert.equal(takesRunNow(undefined), true);
	});
});

describe('scheduleControlsOf', () => {
	it('shows a request source without a schedule as text saying why, with no pill', () => {
		assert.deepEqual(scheduleControlsOf('request', ''), { pill: false, pillNote: '', text: REQUEST_SOURCE_TEXT });
		assert.deepEqual(scheduleControlsOf('request', '  '), { pill: false, pillNote: '', text: REQUEST_SOURCE_TEXT });
	});

	it('keeps the pill of a schedule stored on a request source, marked as not firing', () => {
		assert.deepEqual(scheduleControlsOf('request', '0 8 * * *'), { pill: true, pillNote: REQUEST_SOURCE_PILL_NOTE, text: '' });
	});

	it('leaves listener, scan and unknown sources as they were', () => {
		for (const kind of ['listener', 'scan', undefined] as const) {
			assert.deepEqual(scheduleControlsOf(kind, ''), { pill: true, pillNote: '', text: '' });
			assert.deepEqual(scheduleControlsOf(kind, '*/5 * * * *'), { pill: true, pillNote: '', text: '' });
		}
	});
});

describe('scheduleEditorRulesOf', () => {
	it('offers only Clear on a request source, naming it', () => {
		const rules = scheduleEditorRulesOf('request', 'Webhook');
		assert.equal(rules.clearOnly, true);
		assert.equal(rules.windowRequired, false);
		assert.match(rules.note, /^Webhook is a request source: its callers start it/);
	});

	it('requires a run window on a listener', () => {
		assert.deepEqual(scheduleEditorRulesOf('listener', 'Telegram'), { clearOnly: false, windowRequired: true, note: LISTENER_WINDOW_NOTE });
	});

	it('restricts nothing on a scan or an unknown source', () => {
		assert.deepEqual(scheduleEditorRulesOf('scan', 'Files'), { clearOnly: false, windowRequired: false, note: '' });
		assert.deepEqual(scheduleEditorRulesOf(undefined, 'x'), { clearOnly: false, windowRequired: false, note: '' });
	});
});

describe('scheduleSaveProblem', () => {
	it('always allows a clear', () => {
		assert.equal(scheduleSaveProblem('request', '', null), null);
		assert.equal(scheduleSaveProblem('listener', '', null), null);
	});

	it('refuses a schedule on a request source', () => {
		assert.match(scheduleSaveProblem('request', '0 8 * * *', 1800) ?? '', /request source takes no schedule/);
	});

	it('refuses a listener schedule without a window and accepts one with', () => {
		assert.match(scheduleSaveProblem('listener', '0 8 * * *', null) ?? '', /needs a run window/);
		assert.equal(scheduleSaveProblem('listener', '0 8 * * *', 1800), null);
	});

	it('accepts a scan or an unknown source either way', () => {
		assert.equal(scheduleSaveProblem('scan', '0 8 * * *', null), null);
		assert.equal(scheduleSaveProblem(undefined, '0 8 * * *', null), null);
	});
});
