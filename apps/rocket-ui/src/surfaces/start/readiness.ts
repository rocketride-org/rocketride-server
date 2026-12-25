// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Whether the start screen's first prompt can go out now: the model the turn will ask must belong to a provider that can answer now. */

import { keyFieldOf } from 'shell';
import type { IConnectionType } from 'shell';
import type { ModelChoice, Provider, ProviderId, ProviderOffer } from 'shared/modules/agent/model';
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
 * - failed: the models could not be checked (or the turn's model is on a provider whose node could not be read), and the screen offers to try again;
 * - ready: the model the turn will ask can answer now;
 * - connect: it cannot, and the card shows, starting on the provider the turn would ask, when it has one.
 */
export type Readiness = { readonly kind: 'reading' } | { readonly kind: 'failed' } | { readonly kind: 'ready' } | { readonly kind: 'connect'; readonly setup: ModelSetup; readonly keyFields: ReadonlyMap<ProviderId, string>; readonly provider: ProviderId | undefined };

/** The model the turn would ask among a setup's providers (AgentStartModel.pick). */
export type TurnModel = (setup: ModelSetup) => ModelChoice | undefined;

/**
 * The key field of each provider a key alone connects: one that lists its models (so a default model is
 * there to start on) and whose connection type takes only a key (the shell's keyFieldOf, which also needs
 * the type's standard name, the name the provider's pipeline gives its connection), in the one credential
 * mode its node takes for a type with modes.
 *
 * @param providers - The providers the start screen offers.
 * @param types - The connection types, as `useConnections()` gives them.
 * @returns The field's path, by provider.
 */
export function keyFieldsOf(providers: readonly Provider[], types: readonly IConnectionType[]): Map<ProviderId, string> {
	const fields = new Map<ProviderId, string>();
	for (const provider of providers) {
		if (provider.models.kind !== 'listed') continue;
		const type = types.find((candidate) => candidate.type === provider.credentialType);
		const field = type ? keyFieldOf(type, provider.credentialModes) : null;
		if (field) fields.set(provider.id, field);
	}
	return fields;
}

/** The ready provider of the model the turn would ask, when it can answer now. */
export function askedReady(setup: ModelSetup, turnModel: TurnModel): ProviderOffer | undefined {
	const asked = turnModel(setup);
	return asked && setup.ready.find((provider) => provider.id === asked.provider);
}

/** The start screen's readiness from what was read. */
export function readinessOf(read: 'reading' | 'failed' | SetupRead, turnModel: TurnModel): Readiness {
	if (read === 'reading' || read === 'failed') return { kind: read };
	const { setup, keyFields } = read;
	// step: the turn's model on a provider whose node could not be read cannot be checked
	const asked = turnModel(setup);
	if (asked && setup.unread.includes(asked.provider)) return { kind: 'failed' };
	if (askedReady(setup, turnModel)) return { kind: 'ready' };
	// step: the card needs each provider's key field: a read that could not get them has not checked enough
	if (keyFields === null) return { kind: 'failed' };
	return { kind: 'connect', setup, keyFields, provider: asked?.provider };
}
