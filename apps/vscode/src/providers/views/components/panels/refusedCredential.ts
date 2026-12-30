// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What a connection panel says when the server refused the credential its
 * connection presented, and what the person does next in that panel.
 *
 * Every mode presents a credential, so every mode can be refused:
 *
 * - RocketRide Cloud presents the saved sign-in.
 * - Direct Connect presents the API key typed into its panel.
 * - Local and Service present the key saved for the connection, else the
 *   default key. A server the extension runs accepts any key unless its
 *   environment sets RR_APIKEY, so a refusal there means the server is
 *   running with a key of its own.
 * - Docker presents the key the extension creates the container with, so a
 *   refusal means the container was not created that way.
 *
 * Kept free of React and DOM globals so `src/test` can test the wording
 * under `node:test` without rendering a webview.
 */

// =============================================================================
// TYPES
// =============================================================================

/** The connection modes a panel exists for. */
export type RefusedCredentialMode = 'cloud' | 'onprem' | 'local' | 'service' | 'docker';

/** What the wording depends on. */
export interface IRefusedCredentialFacts {
	/** The connection's mode. */
	mode: RefusedCredentialMode;
	/** Cloud: the name on the saved sign-in, when known. */
	userName?: string;
	/** Cloud: whether the server is known to take a sign-in (its probe answered as a cloud server). */
	canSignIn?: boolean;
}

// =============================================================================
// THE WORDING
// =============================================================================

/**
 * The notice for a refused credential: what was refused, then the next step.
 *
 * @param facts - See {@link IRefusedCredentialFacts}.
 * @returns The sentence(s) the panel shows.
 */
export function refusedCredentialText(facts: IRefusedCredentialFacts): string {
	switch (facts.mode) {
		case 'cloud': {
			const refused = facts.userName ? `The saved sign-in for ${facts.userName} was not accepted by this server.` : 'The saved sign-in was not accepted by this server.';
			return facts.canSignIn ? `${refused} Sign in again to replace it.` : refused;
		}
		case 'onprem':
			return 'The server did not accept this API key. Enter a valid key, then save.';
		case 'local':
			return 'The local server did not accept the key this connection presents. It is running with a key of its own: check for an RR_APIKEY in the environment this editor was started from.';
		case 'service':
			return "The service did not accept the key this connection presents. It is running with a key of its own: check for an RR_APIKEY in the service's environment.";
		case 'docker':
			return 'The container did not accept the key this extension starts it with. Remove the container and install it again from this panel.';
	}
}
