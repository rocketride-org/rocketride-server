// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import type { ConnectionUse, PublicationUses } from 'rocketride';
import { publishCheckOf, refusedCheck } from '../../../components/deploy/publishCheck';
import type { PublishCheck } from '../../../components/deploy/publishCheck';
import { deploymentActions } from './deployOps';

/** A node that names the Claude connection. */
const CLAUDE: ConnectionUse = { node: 'llm_1', title: 'Claude', provider: 'rocketride.llm_anthropic', type: 'anthropic', label: 'Anthropic', name: 'Claude', settings: {}, platformNode: true };

/** What the server answers for each audience: provided, missing, not recorded; '@public' is refused. */
const ANSWERS: Record<string, PublicationUses> = {
	'@me': { uses: [CLAUDE], unavailable: [] },
	'=team/t1': { uses: [CLAUDE], unavailable: [{ ...CLAUDE, reason: 'name_not_found' }] },
	'=team/t2': {},
};

/** Every `deploy.uses` call the realm's client received: the audience and what it was asked of. */
const calls: Array<[target: string, of: unknown]> = [];

// step: the realm's connected client, behind the shell stub's ConnectionManager
const shell = createRequire(__filename)('shell') as Record<string, unknown>;
const client = {
	deploy: {
		uses: async (target: string, of: unknown): Promise<PublicationUses> => {
			calls.push([target, of]);
			const answer = ANSWERS[target];
			if (!answer) throw new Error('You may not publish to the store.');
			return answer;
		},
	},
};
shell.ConnectionManager = { getInstance: () => ({ getClient: () => client, isConnected: () => true }) };

/**
 * What the Publish dialog holds for one ask: the answer as it reads it, or the refusal.
 *
 * @param ask - The host's call.
 * @returns The dialog's check.
 */
async function dialogCheckOf(ask: () => Promise<PublicationUses>): Promise<PublishCheck> {
	try {
		return publishCheckOf(await ask());
	} catch (error) {
		return refusedCheck(error);
	}
}

test("the pipeline's check asks the server of the version for the audience, and the dialog reads provided, missing, not recorded and refused", async () => {
	const checks: PublishCheck[] = [];
	for (const target of ['@me', '=team/t1', '=team/t2', '@public']) checks.push(await dialogCheckOf(() => deploymentActions.uses('docBrain', target, 3)));

	assert.deepEqual(calls, [
		['@me', { projectId: 'docBrain', version: 3 }],
		['=team/t1', { projectId: 'docBrain', version: 3 }],
		['=team/t2', { projectId: 'docBrain', version: 3 }],
		['@public', { projectId: 'docBrain', version: 3 }],
	]);
	assert.deepEqual(checks, [
		{ state: 'answered', uses: [CLAUDE], unavailable: [] },
		{ state: 'answered', uses: [CLAUDE], unavailable: [{ ...CLAUDE, reason: 'name_not_found' }] },
		{ state: 'not_recorded' },
		{ state: 'refused', text: 'You may not publish to the store.' },
	]);
});
