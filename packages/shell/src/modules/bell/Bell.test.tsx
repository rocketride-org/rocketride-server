// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// node:test suite for where a bell row's click goes. Run by
// `./builder shell:test`.

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import type { InboxLine } from 'rocketride';
import { ConnectionManager } from '../../connection/connection';
import { BILLING_SECTION_ID } from '../billing/components/PlanTokensCard';
import { openLine } from './Bell';

afterEach(() => {
	mock.restoreAll();
});

/** Records every event the connection emits. */
function emitted(): Array<[string, unknown]> {
	const events: Array<[string, unknown]> = [];
	mock.method(ConnectionManager.getInstance(), 'emit', (event: string, payload: unknown) => {
		events.push([event, payload]);
	});
	return events;
}

const app = { id: 'p1', name: 'Sample app' };

test('a request to answer opens Settings on Requests', () => {
	const events = emitted();
	openLine({ key: 'asked:r1', kind: 'asked', at: 1, who: 'Member One', app, status: 'open' });
	assert.deepEqual(events, [['shell:openOverlay', { id: 'settings', section: 'account:requests' }]]);
});

test('a tokens line opens Settings on Billing', () => {
	const events = emitted();
	openLine({ key: 'tokens', kind: 'tokens', at: 1, state: 'out', paid: false, workspace: 'Example workspace' });
	assert.deepEqual(events, [['shell:openOverlay', { id: 'settings', section: BILLING_SECTION_ID }]]);
});

test('an answered request and a team line open nothing', () => {
	const events = emitted();
	const lines: InboxLine[] = [
		{ key: 'request:r2', kind: 'request', at: 1, status: 'granted', app },
		{ key: 'team_joined:t1', kind: 'team_joined', at: 1, team: { id: 't1', name: 'Team A', whole: false } },
	];
	for (const l of lines) openLine(l);
	assert.deepEqual(events, []);
});
