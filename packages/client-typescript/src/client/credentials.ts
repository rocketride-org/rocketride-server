/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Credentials API namespace for the RocketRide TypeScript SDK.
 *
 * The per-node credential picker's keyring, for the signed-in person: the
 * credentials of a type they may pick, their pick for one node of a dev
 * pipeline, keeping a pick, adding a credential and testing one. Every
 * command acts for the connection's own person, org and home team; none
 * returns a secret.
 */

import type { RocketRideClient } from './client.js';
import type { CreateCredentialParams, CredentialSummary, CredentialTestResult, NodeCredentialState } from './types/credentials.js';

// =============================================================================
// CREDENTIALS API CLASS
// =============================================================================

/**
 * Typed wrapper around the `rrext_credentials_*` DAP commands.
 *
 * Accessed via `client.credentials` — not instantiated directly. All methods
 * delegate to {@link RocketRideClient.call} which handles envelope
 * unwrapping and error propagation.
 */
export class CredentialsApi {
	/** @param client - The parent RocketRideClient that owns this namespace. */
	constructor(private client: RocketRideClient) {}

	// =========================================================================
	// PICKING
	// =========================================================================

	/**
	 * Lists the credentials of one type the person may pick.
	 *
	 * @param type - The credential type a node declares (such as `qdrant`).
	 * @returns Their own credentials first, then their home team's, then the org's.
	 */
	async usable(type: string): Promise<CredentialSummary[]> {
		const body = await this.client.call<{ credentials?: CredentialSummary[] }>('rrext_credentials_usable', { type });
		return body.credentials ?? [];
	}

	/**
	 * Reads the person's credential for one node of a dev pipeline.
	 *
	 * @param projectId - The pipeline's project id.
	 * @param nodeId - The node's component id in the pipeline.
	 * @param type - The credential type the node declares.
	 * @returns The node's state: `satisfied` when a usable credential is picked, else `missing`.
	 */
	async state(projectId: string, nodeId: string, type: string): Promise<NodeCredentialState> {
		return this.client.call<NodeCredentialState>('rrext_credentials_state', { projectId, nodeId, type });
	}

	/**
	 * Picks a credential for the person's use of one node of a dev pipeline, replacing an earlier pick.
	 * The server refuses a credential the person may not use.
	 *
	 * @param projectId - The pipeline's project id.
	 * @param nodeId - The node's component id in the pipeline.
	 * @param credentialId - The credential's id, from {@link usable}.
	 */
	async pick(projectId: string, nodeId: string, credentialId: string): Promise<void> {
		await this.client.call('rrext_credentials_pick', { projectId, nodeId, credentialId });
	}

	// =========================================================================
	// MANAGING
	// =========================================================================

	/**
	 * Adds a credential for the person, their home team or their org. A team
	 * credential needs `team.admin` on the home team, an org credential an org admin.
	 *
	 * @param params - The type, scope, name, non-secret fields and secret fields.
	 * @returns The new credential's summary; it never carries a secret.
	 */
	async create(params: CreateCredentialParams): Promise<CredentialSummary> {
		const { type, scope, name, fields, secretFields, origin } = params;
		return this.client.call<CredentialSummary>('rrext_credentials_create', {
			type,
			scope,
			name,
			fields: fields ?? {},
			secretFields,
			...(origin !== undefined && { origin }),
		});
	}

	/**
	 * Runs a credential's test: one cheap request to its provider.
	 *
	 * @param credentialId - A credential the person may use.
	 * @returns Whether the provider accepted it, and why not; `available: false` when its type has no test yet.
	 */
	async test(credentialId: string): Promise<CredentialTestResult> {
		return this.client.call<CredentialTestResult>('rrext_credentials_test', { credentialId });
	}
}
