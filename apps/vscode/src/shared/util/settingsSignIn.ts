// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A connection sign-in's return, from the extension host to the Settings tab.
 *
 * Settings › Agent Connections signs a Google or Microsoft connection in
 * through the system browser (`host.settings.oauthStart`). The broker's
 * return reaches the extension host on its deep link, and the host publishes
 * it on a retained topic: retention keeps it for a Settings page that is
 * reloaded during the browser round trip. The page hands it to the sign-in
 * waiting for it (the shell's `deliverSignInReturn`) and retracts it, so it
 * is delivered once. The same path the pipeline editor's node sign-in takes
 * on its document's `:oauth` topic.
 */

/** The retained topic a Settings sign-in's return rides. */
export const SETTINGS_SIGN_IN_TOPIC = 'settings:signIn';

/** A sign-in's return as the host publishes it: the broker's tokens and state, as their query strings. */
export type SettingsSignInReturn = {
	/** JSON text of the tokens the broker returned. */
	tokens: string;
	/** The broker's `state`. */
	state: string;
};

/** The bus a page reads the return from: a retained topic to subscribe to and to retract. */
export interface ISignInReturnBus {
	/** Subscribes to a retained topic; returns the unsubscribe. */
	subscribe(topic: string, handler: (snapshot: unknown) => void): () => void;
	/** Publishes a retained topic; undefined retracts it. */
	publish(topic: string, snapshot: unknown): void;
}

/**
 * Hands each sign-in return the host publishes to the sign-in waiting for
 * it, then retracts it. A snapshot without tokens is not a return.
 *
 * @param bus - The page's bus.
 * @param deliver - Hands the return over (the shell's `deliverSignInReturn`).
 * @returns Stops listening.
 */
export function handSignInReturns(bus: ISignInReturnBus, deliver: (params: SettingsSignInReturn) => unknown): () => void {
	return bus.subscribe(SETTINGS_SIGN_IN_TOPIC, (snapshot) => {
		const held = snapshot as { tokens?: unknown; state?: unknown } | undefined;
		if (typeof held?.tokens !== 'string' || held.tokens.length === 0) return;
		deliver({ tokens: held.tokens, state: typeof held.state === 'string' ? held.state : '' });
		bus.publish(SETTINGS_SIGN_IN_TOPIC, undefined);
	});
}
