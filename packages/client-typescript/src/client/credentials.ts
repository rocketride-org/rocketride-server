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
 * The signed-in person's connections, as the Agent Connections screens use
 * them. A connection is a keyring credential of one type, owned by one level
 * (the person, a team or the organization), with a name. A node names its
 * connection in its config (`"connection": "<name>"`); a run finds that name
 * of the node's type as the caller's own, else their home team's, else the
 * organization's. A connection of that name that is disabled, or does not
 * allow what the node asks for, refuses the run. Every method sends one
 * subcommand of the `rrext_credentials` command, for the caller; none returns
 * a secret.
 */

import type { RocketRideClient } from './client.js';
import type { ConnectionsContext, CreateCredentialParams, CredentialListFilter, CredentialRecord, CredentialSummary, CredentialTestResult, CredentialTypeInfo, UpdateCredentialParams } from './types/credentials.js';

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
	// THE SCREENS
	// =========================================================================

	/**
	 * Reads who the person is to the Agent Connections screens.
	 *
	 * @returns The person, their home team, the teams they administer, the workspace and whether they administer it.
	 */
	async context(): Promise<ConnectionsContext> {
		return this.client.call<ConnectionsContext>('rrext_credentials', { subcommand: 'context' });
	}

	/**
	 * Lists the credential types a connection can be of.
	 *
	 * @returns Each type with its label, standard name, description and resolved fields, by label.
	 */
	async types(): Promise<CredentialTypeInfo[]> {
		const body = await this.client.call<{ types?: CredentialTypeInfo[] }>('rrext_credentials', { subcommand: 'types' });
		return body.types ?? [];
	}

	/**
	 * Asks for a credential's test. The server answers that testing is not
	 * available (`available` false) for every type: a node reaches its
	 * provider itself, with its connection's fields.
	 *
	 * @param credentialId - An active connection of one of the person's levels.
	 * @returns `ok` and `available` false and a message that testing is not available, with no provider verdict.
	 */
	async test(credentialId: string): Promise<CredentialTestResult> {
		return this.client.call<CredentialTestResult>('rrext_credentials', { subcommand: 'test', credentialId });
	}

	// =========================================================================
	// MANAGING
	// =========================================================================

	/**
	 * Adds a connection for the person, a team they administer or their org. A
	 * team connection needs `team.admin` on that team, an org connection an org admin.
	 * Its origin is its type's: the server takes none from the call.
	 *
	 * A team's or the organization's connection is shared with every member of
	 * that level, in any pipeline they run that names it. One of the person's
	 * own with the name of a team's or the organization's overrides it for them.
	 *
	 * @param params - The type, scope (and team), name, non-secret fields, secret fields and what it allows.
	 * @returns The new credential's summary; it never carries a secret.
	 */
	async create(params: CreateCredentialParams): Promise<CredentialSummary> {
		const { type, scope, teamId, name, fields, secretFields, scopes } = params;
		return this.client.call<CredentialSummary>('rrext_credentials', {
			subcommand: 'create',
			type,
			scope,
			name,
			fields: fields ?? {},
			secretFields,
			...(teamId !== undefined && { teamId }),
			...(scopes !== undefined && { scopes }),
		});
	}

	/**
	 * Lists every connection the person can see, whatever its status: their own,
	 * their home team's, those of the teams they administer and the org's, with
	 * whether they may change each (`canEdit`) and whether it is the one its
	 * name finds for them (`used`).
	 *
	 * @param filter - Only this type, scope or status; each optional.
	 * @returns Their own first, then each team's, then the org's; none carries a secret.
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
	 * One credential the caller can see, as {@link list} shows it, with which
	 * secret fields it holds: `secretFieldsHeld` (names, sorted, never a
	 * value), or `heldUnknown` with `heldUnknownReason` when the server cannot
	 * say (a credential not active, or a saved secret that does not open),
	 * never both. One the caller cannot see is refused as an id no credential has.
	 *
	 * @param credentialId - The credential's id, from {@link list}.
	 * @returns The credential; it never carries a secret.
	 */
	async get(credentialId: string): Promise<CredentialRecord> {
		return this.client.call<CredentialRecord>('rrext_credentials', { subcommand: 'get', credentialId });
	}

	/**
	 * Changes a credential: renames it, seals new secret fields, changes its
	 * fields or what it allows, or enables or disables it. Their own needs no
	 * role, a team's `team.admin` on it, the org's an org admin; the server
	 * refuses any other with one message.
	 *
	 * @param credentialId - The credential's id, from {@link list}.
	 * @param changes - What changes; at least one.
	 * @returns The credential as it now is; it never carries a secret.
	 */
	async update(credentialId: string, changes: UpdateCredentialParams): Promise<CredentialRecord> {
		const { name, fields, secretFields, clearSecretFields, destination, status, scopes, revision } = changes;
		return this.client.call<CredentialRecord>('rrext_credentials', {
			subcommand: 'update',
			credentialId,
			...(name !== undefined && { name }),
			...(fields !== undefined && { fields }),
			...(secretFields !== undefined && { secretFields }),
			...(clearSecretFields !== undefined && { clearSecretFields: Array.isArray(clearSecretFields) ? [...clearSecretFields] : clearSecretFields }),
			...(destination !== undefined && { destination }),
			...(status !== undefined && { status }),
			...(scopes !== undefined && { scopes }),
			...(revision !== undefined && { revision }),
		});
	}

	/**
	 * Deletes a credential. A node's config that names it then finds the next
	 * one of that name: the home team's after the person's own, then the
	 * organization's. The same roles as {@link update}.
	 *
	 * @param credentialId - The credential's id, from {@link list}.
	 */
	async delete(credentialId: string): Promise<void> {
		await this.client.call('rrext_credentials', { subcommand: 'delete', credentialId });
	}
}
