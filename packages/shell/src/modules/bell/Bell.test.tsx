// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import test, { mock } from 'node:test';
import { ConnectionManager } from '../../connection/connection';
import { BILLING_SECTION_ID } from '../billing/components/PlanTokensCard';
import { openLine } from './Bell';
import type { InboxLine } from './inboxModel';

const app = { id: 'p1', name: 'Sample app' };

test('openLine: a request to answer opens Requests, tokens and a failed payment open Billing', () => {
	const cases: Array<[InboxLine, unknown[]]> = [
		[{ key: 'asked:r1', kind: 'asked', at: 1, who: 'Member One', app, status: 'open' }, [['shell:openOverlay', { id: 'settings', section: 'account:requests' }]]],
		[{ key: 'tokens', kind: 'tokens', at: 1, state: 'out', paid: false, workspace: 'W' }, [['shell:openOverlay', { id: 'settings', section: BILLING_SECTION_ID }]]],
		[{ key: 'payment_failed', kind: 'payment_failed', at: 1 }, [['shell:openOverlay', { id: 'settings', section: BILLING_SECTION_ID }]]],
	];
	for (const [line, want] of cases) {
		const events: unknown[] = [];
		mock.method(ConnectionManager.getInstance(), 'emit', (...args: unknown[]) => events.push(args));
		openLine(line);
		mock.restoreAll();
		assert.deepEqual(events, want, line.kind);
	}
});
