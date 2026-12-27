// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Whether the start screen's first prompt can go out now: the model the turn will ask must belong to a provider that can answer now. */

import type { ModelChoice, ProviderId, ProviderOffer } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';

/** One read of the models: the setup, and whether the connection types were read with it. */
export interface SetupRead {
	readonly setup: ModelSetup;
	/** The connection types were read: the tray's panel needs them to tell which providers a key alone connects (keyTypeOf). */
	readonly typesRead: boolean;
}

/**
 * What the start screen shows about models:
 * - reading: the first read has not landed (or the server connection is down);
 * - failed: the models could not be checked (or the turn's model is on a provider whose node could not be read), and the screen offers to try again;
 * - ready: the model the turn will ask can answer now;
 * - connect: it cannot, and the card shows, starting on the provider the turn would ask, when it has one.
 */
export type Readiness = { readonly kind: 'reading' } | { readonly kind: 'failed' } | { readonly kind: 'ready' } | { readonly kind: 'connect'; readonly setup: ModelSetup; readonly provider: ProviderId | undefined };

/** The model the turn would ask among a setup's providers (AgentStartModel.pick). */
export type TurnModel = (setup: ModelSetup) => ModelChoice | undefined;

/** The ready provider of the model the turn would ask, when it can answer now. */
export function askedReady(setup: ModelSetup, turnModel: TurnModel): ProviderOffer | undefined {
	const asked = turnModel(setup);
	return asked && setup.ready.find((provider) => provider.id === asked.provider);
}

/** The start screen's readiness from what was read. */
export function readinessOf(read: 'reading' | 'failed' | SetupRead, turnModel: TurnModel): Readiness {
	if (read === 'reading' || read === 'failed') return { kind: read };
	const { setup, typesRead } = read;
	// step: the turn's model on a provider whose node could not be read cannot be checked
	const asked = turnModel(setup);
	if (asked && setup.unread.includes(asked.provider)) return { kind: 'failed' };
	if (askedReady(setup, turnModel)) return { kind: 'ready' };
	// step: the tray needs the connection types to know which providers a key alone connects: a read that could not get them has not checked enough
	if (!typesRead) return { kind: 'failed' };
	return { kind: 'connect', setup, provider: asked?.provider };
}
