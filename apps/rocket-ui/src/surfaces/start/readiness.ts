// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Whether the start screen's first prompt can go out now: the model the turn will ask must belong to a provider that can answer now. */

import type { ModelChoice, Provider, ProviderId } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';

/** One read of the models: the setup and each key-only provider's field. */
export interface SetupRead {
	readonly setup: ModelSetup;
	/** Each key-only provider's key field; null when the connection types could not be read. */
	readonly keyFields: ReadonlyMap<ProviderId, string> | null;
}

/**
 * What the start screen shows about models:
 * - reading: the first read has not landed (or the server connection is down);
 * - failed: the models could not be checked, and the screen offers to try again;
 * - ready: the model the turn will ask can answer now;
 * - connect: it cannot, and the card shows, starting on the provider the turn would ask, when it has one.
 */
export type Readiness = { readonly kind: 'reading' } | { readonly kind: 'failed' } | { readonly kind: 'ready' } | { readonly kind: 'connect'; readonly setup: ModelSetup; readonly keyFields: ReadonlyMap<ProviderId, string>; readonly provider: ProviderId | undefined };

/** The model the turn would ask among a setup's providers (AgentStartModel.pick). */
export type TurnModel = (setup: ModelSetup) => ModelChoice | undefined;

/** The ready provider of the model the turn would ask, when it can answer now. */
export function askedReady(setup: ModelSetup, turnModel: TurnModel): Provider | undefined {
	const asked = turnModel(setup);
	return asked && setup.ready.find((provider) => provider.id === asked.provider);
}

/** The start screen's readiness from what was read. */
export function readinessOf(read: 'reading' | 'failed' | SetupRead, turnModel: TurnModel): Readiness {
	if (read === 'reading' || read === 'failed') return { kind: read };
	const { setup, keyFields } = read;
	const asked = turnModel(setup);
	if (asked && setup.ready.some((provider) => provider.id === asked.provider)) return { kind: 'ready' };
	// step: the card needs each provider's key field: a read that could not get them has not checked enough
	if (keyFields === null) return { kind: 'failed' };
	return { kind: 'connect', setup, keyFields, provider: asked?.provider };
}
