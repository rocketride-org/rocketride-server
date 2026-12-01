// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// NODE-CONFIG CREDENTIALS — the keyring seam over the client SDK
// =============================================================================
//
// The CredentialsApi the picker talks to, implemented over the connected
// client's `client.credentials` (the `rrext_credentials_*` commands). Each
// operation maps one to one: the same arguments, the same shapes, copied
// field by field so nothing the seam does not name reaches the UI.
//
// A refusal surfaces as the seam's error: an Error whose message is the
// server's words for a person (the line and the dialog show it as is). The
// adapter logs nothing, so no secret field can reach a console from here.
// =============================================================================

import type { CreateCredentialParams, CredentialSummary as SdkCredentialSummary, CredentialTestResult as SdkCredentialTestResult, NodeCredentialState as SdkNodeCredentialState } from 'rocketride';

import type { CreateCredentialInput, CredentialSummary, CredentialTestResult, CredentialsApi, NodeCredentialState } from './api';

// =============================================================================
// TYPES
// =============================================================================

/**
 * The part of the client the adapter calls: `client.credentials`, as the
 * connected RocketRideClient carries it. Named structurally, so the shell's
 * client (root or realm) and a test's fake both fit without either being
 * the other.
 */
export interface ICredentialsClient {
	/** The SDK's credentials namespace. */
	readonly credentials: {
		/** The credentials of one type the person may pick. */
		usable(type: string): Promise<SdkCredentialSummary[]>;
		/** The person's credential for one node of a dev pipeline. */
		state(projectId: string, nodeId: string, type: string): Promise<SdkNodeCredentialState>;
		/** Keeps the person's pick for one node of a dev pipeline. */
		pick(projectId: string, nodeId: string, credentialId: string): Promise<void>;
		/** Adds a credential. */
		create(params: CreateCredentialParams): Promise<SdkCredentialSummary>;
		/** Runs a credential's test. */
		test(credentialId: string): Promise<SdkCredentialTestResult>;
	};
}

// =============================================================================
// HELPERS
// =============================================================================

/** What a rejection reads as when it carries no words of its own. */
const NO_WORDS = 'The keyring did not say why';

/**
 * A rejection as the seam's error. An Error is passed on as it is: its
 * message is the server's words for a person, and its code stays readable to
 * any caller that classifies on it. Anything else thrown becomes an Error with
 * readable words, so the line never shows "[object Object]".
 *
 * @param caught - What the SDK call rejected with.
 * @returns The error to reject with.
 */
export function seamError(caught: unknown): Error {
	// An Error already says what happened
	if (caught instanceof Error) return caught;
	// A thrown message, bare or in an object: its words
	if (typeof caught === 'string' && caught.length > 0) return new Error(caught);
	const message = caught !== null && typeof caught === 'object' ? (caught as { message?: unknown }).message : undefined;
	if (typeof message === 'string' && message.length > 0) return new Error(message);
	// Nothing to read: say so rather than print the value
	return new Error(NO_WORDS);
}

/**
 * Runs one SDK call, rejecting with the seam's error when it fails.
 *
 * @param run - The call.
 * @returns What the call resolved with.
 */
async function surfaced<T>(run: () => Promise<T>): Promise<T> {
	try {
		return await run();
	} catch (caught) {
		throw seamError(caught);
	}
}

/**
 * A credential summary as the seam names it, field by field.
 *
 * @param summary - The SDK's summary.
 * @returns The seam's summary.
 */
function toSummary(summary: SdkCredentialSummary): CredentialSummary {
	return { id: summary.id, scope: summary.scope, scopeName: summary.scopeName, type: summary.type, name: summary.name, origin: summary.origin, status: summary.status };
}

/**
 * A node's credential state as the seam names it, field by field; `pickId`
 * only when the server reports a pick.
 *
 * @param state - The SDK's state.
 * @returns The seam's state.
 */
function toNodeState(state: SdkNodeCredentialState): NodeCredentialState {
	return { nodeId: state.nodeId, type: state.type, ...(state.pickId !== undefined ? { pickId: state.pickId } : {}), scopes: [...state.scopes], state: state.state };
}

// =============================================================================
// FACTORY
// =============================================================================

/**
 * Creates the keyring seam over a connected client's `client.credentials`.
 *
 * @param client - The connected client (the shell's `useClient()`).
 * @returns The seam.
 */
export function sdkCredentialsApi(client: ICredentialsClient): CredentialsApi {
	return {
		async usable(type) {
			// Own first, then the home team's, then the org's: the server's order is kept
			const rows = await surfaced(() => client.credentials.usable(type));
			return rows.map(toSummary);
		},

		async state(projectId, nodeId, type) {
			return toNodeState(await surfaced(() => client.credentials.state(projectId, nodeId, type)));
		},

		async pick(projectId, nodeId, credentialId) {
			await surfaced(() => client.credentials.pick(projectId, nodeId, credentialId));
		},

		async create(input: CreateCredentialInput) {
			// The input as the SDK takes it; an origin only when the form found one,
			// so a type with a fixed origin keeps it
			const params: CreateCredentialParams = { type: input.type, scope: input.scope, name: input.name, fields: input.fields, secretFields: input.secretFields, ...(input.origin !== undefined ? { origin: input.origin } : {}) };
			return toSummary(await surfaced(() => client.credentials.create(params)));
		},

		async test(credentialId): Promise<CredentialTestResult> {
			// The verdict; whether there was a test at all and the provider's words only when the server sent them
			const result = await surfaced(() => client.credentials.test(credentialId));
			return { ok: result.ok, ...(result.available !== undefined ? { available: result.available } : {}), ...(result.message !== undefined ? { message: result.message } : {}) };
		},
	};
}
