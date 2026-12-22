// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { ConnectionUse, PublicationUses } from 'rocketride';
import { publishCheckOf, refusedCheck } from '../../components/deploy/publishCheck';
import type { PublishCheck } from '../../components/deploy/publishCheck';
import { createBusAppBuilderHost } from './busHost';
import type { IAppBuilderBus } from './busHost';

/** A node in the app's pipeline that names the Claude connection. */
const CLAUDE: ConnectionUse = { node: 'llm_1', title: 'Claude', provider: 'rocketride.llm_anthropic', type: 'anthropic', label: 'Anthropic', name: 'Claude', settings: {}, platformNode: true, pipe: 'pipelines/chat.pipe' };

/** What the server answers for each audience: provided, missing, not recorded; '@public' is refused. */
const ANSWERS: Record<string, PublicationUses> = {
	'@me': { uses: [CLAUDE], unavailable: [] },
	'=team/t1': { uses: [CLAUDE], unavailable: [{ ...CLAUDE, reason: 'connection_disabled' }] },
	'=team/t2': {},
};

/**
 * A realm whose client answers `deploy.uses` from {@link ANSWERS} and records each call, for an
 * organization whose developer id is `acme`.
 *
 * @returns The bus and the calls.
 */
function realm(): { bus: IAppBuilderBus; calls: Array<[target: string, of: unknown]> } {
	const calls: Array<[target: string, of: unknown]> = [];
	const client = {
		deploy: {
			uses: async (target: string, of: unknown): Promise<PublicationUses> => {
				calls.push([target, of]);
				const answer = ANSWERS[target];
				if (!answer) throw new Error('Publishing to the store needs an approved version you may publish.');
				return answer;
			},
		},
	};
	const bus: IAppBuilderBus = {
		getClient: () => client,
		on: () => () => undefined,
		getAccountInfo: () => ({ organization: { developerId: 'acme' } }),
	};
	return { bus, calls };
}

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

test("the App Builder's check asks the server of the app version by its registry name, and the dialog reads provided, missing, not recorded and refused", async () => {
	const { bus, calls } = realm();
	const host = createBusAppBuilderHost({ bus, appId: 'daybook', hasReviewLadder: true });

	const checks: PublishCheck[] = [];
	for (const target of ['@me', '=team/t1', '=team/t2', '@public']) checks.push(await dialogCheckOf(async () => (host.publishCheck as NonNullable<typeof host.publishCheck>).uses(4, target)));

	assert.deepEqual(calls, [
		['@me', { appId: 'acme.daybook', version: 4 }],
		['=team/t1', { appId: 'acme.daybook', version: 4 }],
		['=team/t2', { appId: 'acme.daybook', version: 4 }],
		['@public', { appId: 'acme.daybook', version: 4 }],
	]);
	assert.deepEqual(checks, [
		{ state: 'answered', uses: [CLAUDE], unavailable: [] },
		{ state: 'answered', uses: [CLAUDE], unavailable: [{ ...CLAUDE, reason: 'connection_disabled' }] },
		{ state: 'not_recorded' },
		{ state: 'refused', text: 'Publishing to the store needs an approved version you may publish.' },
	]);
	// The builder cannot open a pipe file at a node, so the dialog offers no "Choose another…"
	assert.equal(host.publishCheck?.openNode, undefined);
});

test("the App Builder's check refuses before asking while the organization has no developer id", async () => {
	const { bus, calls } = realm();
	const host = createBusAppBuilderHost({ bus: { ...bus, getAccountInfo: () => ({ organization: { developerId: null } }) }, appId: 'daybook', hasReviewLadder: true });

	const check = await dialogCheckOf(async () => (host.publishCheck as NonNullable<typeof host.publishCheck>).uses(4, '@me'));

	assert.deepEqual(check, { state: 'refused', text: 'Deploying or publishing an app requires a registered developer id, and your organization has none. An org admin registers it on the page RocketRide opens with.' });
	assert.deepEqual(calls, []);
});
