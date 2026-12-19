// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Stored environment variables have been removed: account.getEnv, setEnv and
 * getEnvironmentKeys reject with a CommandException carrying one sentence and
 * send nothing to the server.
 */

import { describe, it, expect, jest } from '@jest/globals';
import { AccountApi } from '../src/client/account';
import { CONST_ENV_MASK } from '../src/client/constants';
import { CommandException } from '../src/client/exceptions';
import type { RocketRideClient } from '../src/client';

const SENTENCE = 'Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections).';

function fakeClient() {
	const call = jest.fn(async (_command: string, _args?: Record<string, unknown>) => ({}) as Record<string, unknown>);
	const request = jest.fn(async (_message: unknown) => ({}) as Record<string, unknown>);
	const client = { call, request } as unknown as RocketRideClient;
	return { client, call, request };
}

const calls: Array<[string, (api: AccountApi) => Promise<unknown>]> = [
	['getEnvironmentKeys', (api) => api.getEnvironmentKeys()],
	['getEnv user', (api) => api.getEnv('user')],
	['getEnv team', (api) => api.getEnv('team', 'team-1')],
	['getEnv org', (api) => api.getEnv('org', 'org-1')],
	['setEnv user', (api) => api.setEnv('user', { ROCKETRIDE_A: 'a', ROCKETRIDE_B: null, ROCKETRIDE_C: CONST_ENV_MASK })],
	['setEnv team', (api) => api.setEnv('team', { ROCKETRIDE_A: 'a' }, 'team-1')],
	['setEnv org', (api) => api.setEnv('org', {}, 'org-1')],
];

describe('AccountApi stored environment calls', () => {
	it.each(calls)('%s rejects with the removal sentence and sends nothing', async (_name, run) => {
		const { client, call, request } = fakeClient();

		const result = run(new AccountApi(client));

		await expect(result).rejects.toBeInstanceOf(CommandException);
		await expect(result).rejects.toThrow(SENTENCE);
		expect(call).not.toHaveBeenCalled();
		expect(request).not.toHaveBeenCalled();
	});
});
