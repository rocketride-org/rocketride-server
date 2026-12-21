// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import test, { mock } from 'node:test';
import type { InboxLine } from 'rocketride';
import { ConnectionManager } from '../../connection/connection';
import { BILLING_SECTION_ID } from '../billing/components/PlanTokensCard';
import { openLine } from './Bell';

const app = { id: 'p1', name: 'Sample app' };

test('openLine: a request to answer opens Requests, tokens opens Billing, the rest open nothing', () => {
	const cases: Array<[InboxLine, unknown[]]> = [
		[{ key: 'asked:r1', kind: 'asked', at: 1, who: 'Member One', app, status: 'open' }, [['shell:openOverlay', { id: 'settings', section: 'account:requests' }]]],
		[{ key: 'tokens', kind: 'tokens', at: 1, state: 'out', paid: false, workspace: 'W' }, [['shell:openOverlay', { id: 'settings', section: BILLING_SECTION_ID }]]],
		[{ key: 'request:r2', kind: 'request', at: 1, status: 'granted', app }, []],
		[{ key: 'team_joined:t1', kind: 'team_joined', at: 1, team: { id: 't1', name: 'Team A', whole: false } }, []],
	];
	for (const [line, want] of cases) {
		const events: unknown[] = [];
		mock.method(ConnectionManager.getInstance(), 'emit', (...args: unknown[]) => events.push(args));
		openLine(line);
		mock.restoreAll();
		assert.deepEqual(events, want, line.kind);
	}
});
