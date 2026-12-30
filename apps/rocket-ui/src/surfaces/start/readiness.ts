// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Whether the start screen's first prompt can go out now: the model the turn will ask must belong to a provider that can answer now. */

import { allows, findConnection } from 'shell';
import type { IConnection, IConnectionType } from 'shell';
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
 * - ready: the model the turn will ask can answer now; or, when its connection does not allow it, `use` can, a
 *   model of the same provider that the conversation has to be set to first;
 * - connect: it cannot, and the card shows, starting on the provider the turn would ask, when it has one
 *   (`no-models`: that provider's connection serves, but allows none of its models). Its setup is the one the
 *   chip and the tray are drawn over (allowedSetup).
 */
export type Readiness = { readonly kind: 'reading' } | { readonly kind: 'failed' } | { readonly kind: 'ready'; readonly use?: ModelChoice } | { readonly kind: 'connect'; readonly setup: ModelSetup; readonly provider: ProviderId | undefined; readonly reason?: 'no-models' };

/** The model the turn would ask among a setup's providers (AgentStartModel.pick). */
export type TurnModel = (setup: ModelSetup) => ModelChoice | undefined;

/** Whether the provider's connection allows the model. What cannot be told counts as allowed: it never blocks a start. */
export type ModelAllowed = (provider: ProviderOffer, model: string) => boolean;

/**
 * The rule over the person's connections: a model is refused only when the provider's connection type narrows
 * models, the connection its name finds says which it allows, and the model is not among them.
 *
 * @param connections - The person's connections, as `useConnections()` gives them.
 * @param types - The connection types, as `useConnections()` gives them.
 */
export function modelAllowedBy(connections: IConnection[], types: readonly IConnectionType[]): ModelAllowed {
	return (provider, model) => {
		const scope = types.find((type) => type.type === provider.credentialType)?.scopes?.find(({ field }) => field === 'model');
		const allowed = scope && findConnection(connections, provider.credentialType, provider.connectionName, provider.credentialModes)?.scopes?.model;
		return !scope || allowed === undefined || allowed === null || allows(allowed, model, { segment: !!scope.segment });
	};
}

/** The first model a provider lists that its connection allows: its default first, one its node marks deprecated last. */
function firstAllowed(provider: ProviderOffer, modelAllowed: ModelAllowed): string | undefined {
	if (provider.models.kind !== 'listed') return undefined;
	const { default: start, offers, retired } = provider.models;
	return [start, ...offers.map(({ model }) => model), ...retired.map(({ model }) => model)].find((model) => modelAllowed(provider, model));
}

/** What a connection that allows none of its provider's models adds to the provider's line, as a connection that is off adds `(disabled)`. */
const NO_MODELS_ON = 'no models turned on';

/**
 * The setup the start screen's chip and tray are drawn over: each provider lists only the models its connection
 * allows, starting on the first of them, and a provider whose connection allows none is not ready: its connection
 * is one to open, not one to use, so the panel offers to open it and the chip says the same. A provider that
 * takes typed names is left as it is: the name is the person's own. The shared panel shows only the providers it
 * is given, so the chat's own picker is not narrowed.
 *
 * @param setup - What was read.
 * @param modelAllowed - Whether a provider's connection allows a model.
 */
export function allowedSetup(setup: ModelSetup, modelAllowed: ModelAllowed): ModelSetup {
	const none = new Set<ProviderId>();
	const narrowed = (provider: ProviderOffer): ProviderOffer => {
		if (provider.models.kind !== 'listed' || !setup.ready.some((ready) => ready.id === provider.id)) return provider;
		const { offers, retired } = provider.models;
		const start = firstAllowed(provider, modelAllowed);
		if (start === undefined) {
			none.add(provider.id);
			return { ...provider, connection: provider.connection && { ...provider.connection, ready: false }, connectionText: `${provider.connectionText} (${NO_MODELS_ON})` };
		}
		const kept = offers.filter(({ model }) => modelAllowed(provider, model));
		const keptRetired = retired.filter(({ model }) => modelAllowed(provider, model));
		if (kept.length === offers.length && keptRetired.length === retired.length) return provider;
		return { ...provider, models: { kind: 'listed', offers: kept, retired: keptRetired, default: start } };
	};
	const providers = setup.providers.map(narrowed);
	if (providers.every((provider, at) => provider === setup.providers[at])) return setup;
	const ready = setup.ready.filter((was) => !none.has(was.id)).map((was) => providers.find((provider) => provider.id === was.id) ?? was);
	return { ...setup, providers, ready };
}

/** The ready provider of the model the turn would ask, when it can answer now. */
export function askedReady(setup: ModelSetup, turnModel: TurnModel): ProviderOffer | undefined {
	const asked = turnModel(setup);
	return asked && setup.ready.find((provider) => provider.id === asked.provider);
}

/** The start screen's readiness from what was read. */
export function readinessOf(read: 'reading' | 'failed' | SetupRead, turnModel: TurnModel, modelAllowed: ModelAllowed = () => true): Readiness {
	if (read === 'reading' || read === 'failed') return { kind: read };
	const { setup, typesRead } = read;
	// step: the turn's model on a provider whose node could not be read cannot be checked
	const asked = turnModel(setup);
	if (asked && setup.unread.includes(asked.provider)) return { kind: 'failed' };
	// step: a typed model name is the person's own and lists nothing to move to, so it is left to the turn
	const provider = askedReady(setup, turnModel);
	if (asked && provider) {
		if (provider.models.kind === 'typed' || modelAllowed(provider, asked.model)) return { kind: 'ready' };
		const model = firstAllowed(provider, modelAllowed);
		if (model !== undefined) return { kind: 'ready', use: { provider: provider.id, model } };
	}
	// step: the tray needs the connection types to know which providers a key alone connects: a read that could not get them has not checked enough
	if (!typesRead) return { kind: 'failed' };
	// step: a connection that allows none of its provider's models is one to open, not one to use, so the tray counts it as not ready
	return { kind: 'connect', setup: allowedSetup(setup, modelAllowed), provider: asked?.provider, ...(provider ? { reason: 'no-models' as const } : {}) };
}
