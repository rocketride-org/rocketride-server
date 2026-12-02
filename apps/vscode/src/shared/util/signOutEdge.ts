// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * The sign-out edge the extension host sends its webviews (`client.logout`).
 *
 * Every webview mirrors the DEVELOPMENT connection's account, in every
 * connection mode. The extension has no logout() of its own: a sign-out is a
 * credential going away (the cloud session in cloud mode, the API key in
 * on-prem mode), then a disconnect. The account topic goes null on that
 * disconnect, and on every other one, a dropped network included, so a null
 * account alone is never the edge. The edge is: the realms hold an account,
 * and the development connection's credential is gone. It is checked when
 * the account goes null and whenever a credential store changes, and sent
 * once per account (a sign-out seen by both checks is one edge).
 *
 * Pure: the host injects the credential read and the broadcast, so node:test
 * drives the rules.
 */

import { connectionModeRequiresApiKey, connectionModeUsesOAuth } from './connectionModeAuth';

// =============================================================================
// TYPES
// =============================================================================

/** What the edge reads and does, injected by the host. */
export interface ISignOutEdgeDeps {
	/** Whether the development connection's credential is stored now ({@link credentialPresent}). */
	credentialPresent(): Promise<boolean>;
	/** Sends the sign-out edge to every attached realm. */
	broadcast(): void;
}

/** The edge's state machine. */
export interface ISignOutEdge {
	/**
	 * The account the realms mirror was just published. A present one arms the
	 * edge; a null one checks for a sign-out.
	 *
	 * @param present - Whether an account was published (false for null).
	 * @returns Settles when the check (if any) is done.
	 */
	accountPublished(present: boolean): Promise<void>;
	/**
	 * A credential store changed (a cloud session, an API key): checks for a sign-out.
	 *
	 * @returns Settles when the check is done.
	 */
	credentialChanged(): Promise<void>;
}

// =============================================================================
// FUNCTIONS
// =============================================================================

/**
 * Whether a connection of this mode holds the credential a person signs in with.
 *
 * @param mode - The connection mode.
 * @param cloudSignedIn - Reads whether a cloud session is stored (called for cloud mode only).
 * @param apiKey - The connection's stored API key ('' when none).
 * @returns For cloud, whether a session is stored; for on-prem, whether an
 *   API key is; true for the modes with no sign-in (local, docker, service).
 */
export async function credentialPresent(mode: string, cloudSignedIn: () => Promise<boolean>, apiKey: string): Promise<boolean> {
	if (connectionModeUsesOAuth(mode)) return cloudSignedIn();
	if (connectionModeRequiresApiKey(mode)) return apiKey.trim() !== '';
	return true;
}

/**
 * Builds the sign-out edge over the host's credential read and broadcast.
 * Checks run one after another, so two quick changes are judged in order.
 *
 * @param deps - {@link ISignOutEdgeDeps}.
 * @returns The edge.
 */
export function createSignOutEdge(deps: ISignOutEdgeDeps): ISignOutEdge {
	// True while the realms hold an account no edge has ended yet
	let armed = false;
	let checks: Promise<void> = Promise.resolve();

	/** Sends the edge when the realms hold an account and the credential is gone. */
	const check = (): Promise<void> => {
		checks = checks.then(async () => {
			if (!armed) return;
			let present = true;
			try {
				present = await deps.credentialPresent();
			} catch {
				return; // an unreadable store is no evidence of a sign-out
			}
			if (present || !armed) return;
			armed = false;
			deps.broadcast();
		});
		return checks;
	};

	return {
		accountPublished(present: boolean): Promise<void> {
			// In the same order as the checks: one still running for the
			// previous account never ends this one
			if (present) {
				checks = checks.then(() => {
					armed = true;
				});
				return checks;
			}
			return check();
		},
		credentialChanged: check,
	};
}
