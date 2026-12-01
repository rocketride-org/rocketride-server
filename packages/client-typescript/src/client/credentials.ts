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
 * The signed-in person's keyring: the credentials of a type they may pick,
 * their pick for one node of a dev pipeline, keeping a pick and testing a
 * credential; and managing their credentials: adding, listing, changing and
 * deleting them. Every method sends one subcommand of the `rrext_credentials`
 * command and acts for the connection's own person, org and home team; none
 * returns a secret.
 */

import type { RocketRideClient } from './client.js';
import type { CreateCredentialParams, CredentialListFilter, CredentialRecord, CredentialSummary, CredentialTestResult, NodeCredentialState, UpdateCredentialParams } from './types/credentials.js';

// =============================================================================
// CREDENTIALS API CLASS
// =============================================================================

/**
 * Typed wrapper around the `rrext_credentials` DAP command and its subcommands.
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
	 * Lists the active credentials of one type the person may pick.
	 *
	 * @param type - The credential type a node declares (such as `qdrant`).
	 * @returns Their own credentials first, then their home team's, then the org's.
	 */
	async usable(type: string): Promise<CredentialSummary[]> {
		const body = await this.client.call<{ credentials?: CredentialSummary[] }>('rrext_credentials', { subcommand: 'usable', type });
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
		return this.client.call<NodeCredentialState>('rrext_credentials', { subcommand: 'state', projectId, nodeId, type });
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
		await this.client.call('rrext_credentials', { subcommand: 'pick', projectId, nodeId, credentialId });
	}

	/**
	 * Runs a credential's test: one cheap request to its provider.
	 *
	 * @param credentialId - A credential the person may use.
	 * @returns Whether the provider accepted it, and why not; `available: false` when its type has no test yet.
	 */
	async test(credentialId: string): Promise<CredentialTestResult> {
		return this.client.call<CredentialTestResult>('rrext_credentials', { subcommand: 'test', credentialId });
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
		return this.client.call<CredentialSummary>('rrext_credentials', {
			subcommand: 'create',
			type,
			scope,
			name,
			fields: fields ?? {},
			secretFields,
			...(origin !== undefined && { origin }),
		});
	}

	/**
	 * Lists every credential the person can see, whatever its status: their own,
	 * their home team's and the org's, with whether they may change each.
	 *
	 * @param filter - Only this type, scope or status; each optional.
	 * @returns Their own first, then their home team's, then the org's; none carries a secret.
	 */
	async list(filter: CredentialListFilter = {}): Promise<CredentialRecord[]> {
		const { type, scope, status } = filter;
		const body = await this.client.call<{ credentials?: CredentialRecord[] }>('rrext_credentials', {
			subcommand: 'list',
			...(type !== undefined && { type }),
			...(scope !== undefined && { scope }),
			...(status !== undefined && { status }),
		});
		return body.credentials ?? [];
	}

	/**
	 * Changes a credential: renames it, seals new secret fields, changes its
	 * destination or fields, or enables or disables it. Their own needs no role,
	 * the home team's `team.admin` on it, the org's an org admin; the server
	 * refuses any other with one message.
	 *
	 * @param credentialId - The credential's id, from {@link list}.
	 * @param changes - What changes; at least one.
	 * @returns The credential as it now is; it never carries a secret.
	 */
	async update(credentialId: string, changes: UpdateCredentialParams): Promise<CredentialRecord> {
		const { name, fields, secretFields, origin, status } = changes;
		return this.client.call<CredentialRecord>('rrext_credentials', {
			subcommand: 'update',
			credentialId,
			...(name !== undefined && { name }),
			...(fields !== undefined && { fields }),
			...(secretFields !== undefined && { secretFields }),
			...(origin !== undefined && { origin }),
			...(status !== undefined && { status }),
		});
	}

	/**
	 * Deletes a credential and every pick of it. The same roles as {@link update}.
	 *
	 * @param credentialId - The credential's id, from {@link list}.
	 */
	async delete(credentialId: string): Promise<void> {
		await this.client.call('rrext_credentials', { subcommand: 'delete', credentialId });
	}
}
