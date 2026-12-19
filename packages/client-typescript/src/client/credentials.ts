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
 * The signed-in person's keyring, as the Agent Connections screens use it. A
 * connection is a keyring credential owned by one level: the person, a team or
 * the workspace (the org). Each level has one default connection per type: the
 * one it set, else its oldest usable one. A use (a node of an app or agent
 * that reaches a service) resolves for its person by the ladder: the
 * connection of their own they chose for it, else their own default, else
 * their home team's, else the workspace's. Every method sends one subcommand
 * of the `rrext_credentials` command and acts for the connection's own
 * person, org and teams; none returns a secret.
 */

import type { RocketRideClient } from './client.js';
import type { ConnectionsContext, CreateCredentialParams, CredentialListFilter, CredentialRecord, CredentialsOverview, CredentialSummary, CredentialTestResult, CredentialTypeInfo, CredentialUseChoice, UpdateCredentialParams } from './types/credentials.js';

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
	 * @returns Each type with its label, description and resolved fields, by label.
	 */
	async types(): Promise<CredentialTypeInfo[]> {
		const body = await this.client.call<{ types?: CredentialTypeInfo[] }>('rrext_credentials', { subcommand: 'types' });
		return body.types ?? [];
	}

	/**
	 * Reads everything the Agent Connections screens show, resolved by the
	 * server for the person: who they are, the connections they see (their
	 * own, their home team's and the workspace's) and the credential uses
	 * visible to them (a node of an app or agent that needs a connection),
	 * each with the connection it resolves to now. A use is listed once a
	 * validation or a run has recorded it: one of a published agent or app of
	 * the org, or of the person's own dev pipelines (never another person's).
	 * It is not an inventory of every published agent or app: one with no
	 * credentialed node, or never validated or run, has no use to list.
	 *
	 * @returns The person's context, connections and uses; each use answers what it uses (`using`), what it still needs (`missing`), the person's own choice and the options it offers.
	 */
	async overview(): Promise<CredentialsOverview> {
		return this.client.call<CredentialsOverview>('rrext_credentials', { subcommand: 'overview' });
	}

	// =========================================================================
	// CHOOSING
	// =========================================================================

	/**
	 * Sets or clears what the person's own runs use for one use. Only a
	 * connection of the person's own, active and of the use's type, can be
	 * chosen; the server refuses any other. Choosing their current default for
	 * the type stores nothing: the ladder gives the same answer.
	 *
	 * @param agentKey - The app's or agent's key, from {@link overview}.
	 * @param nodeId - The node's component id in the pipeline.
	 * @param credentialId - One of the person's own connections, or null to clear their choice.
	 * @returns The use and the person's stored choice for it, null when none is stored.
	 */
	async use(agentKey: string, nodeId: string, credentialId: string | null): Promise<CredentialUseChoice> {
		return this.client.call<CredentialUseChoice>('rrext_credentials', { subcommand: 'use', agentKey, nodeId, credentialId });
	}

	/**
	 * Makes a connection its level's default for its type: the one every use
	 * of that level falls back to. The same roles as {@link update}.
	 *
	 * @param credentialId - The connection's id, from {@link list} or {@link overview}.
	 * @returns The connection as it now is (`isDefault` true); it never carries a secret.
	 */
	async setDefault(credentialId: string): Promise<CredentialRecord> {
		return this.client.call<CredentialRecord>('rrext_credentials', { subcommand: 'setDefault', credentialId });
	}

	/**
	 * Adds scopes or targets (a collection's name) to what a connection allows.
	 * What a refused run names as needing additional access is what this takes.
	 * The same roles as {@link update}.
	 *
	 * @param credentialId - The connection's id, from {@link list}.
	 * @param scopes - The names and targets to add, at least one.
	 * @returns The connection as it now is; it never carries a secret.
	 */
	async allow(credentialId: string, scopes: string[]): Promise<CredentialRecord> {
		return this.client.call<CredentialRecord>('rrext_credentials', { subcommand: 'allow', credentialId, scopes });
	}

	/**
	 * Asks for a credential's test. The current server answers that testing is
	 * not available (`available` false) for every type: a node reaches its
	 * provider itself, with its connection's fields.
	 *
	 * @param credentialId - An active connection of one of the person's levels.
	 * @param scopes - For compatibility only; the current server ignores it. An older server tested these targets (a node's own; omitted, the connection's own), and a pattern among them ran the type's listing test.
	 * @param node - For compatibility only; the current server ignores it. An older server ran the Test for this component (`store_postgres`), and a database lacking what it needed (`needs`, pgvector) failed.
	 * @returns From the current server: `ok` and `available` false and a message that testing is not available, with no provider verdict. An older server answered whether the provider accepted it, and why not, per target.
	 */
	async test(credentialId: string, scopes?: string[], node?: string): Promise<CredentialTestResult> {
		return this.client.call<CredentialTestResult>('rrext_credentials', { subcommand: 'test', credentialId, ...(scopes ? { scopes } : {}), ...(node ? { node } : {}) });
	}

	// =========================================================================
	// MANAGING
	// =========================================================================

	/**
	 * Adds a connection for the person, a team they administer or their org. A
	 * team connection needs `team.admin` on that team, an org connection an org admin.
	 * Its origin is its type's: the server takes none from the call.
	 *
	 * @param params - The type, scope (and team), name, non-secret fields and secret fields.
	 * @returns The new credential's summary; it never carries a secret.
	 */
	async create(params: CreateCredentialParams): Promise<CredentialSummary> {
		const { type, scope, teamId, name, fields, secretFields } = params;
		return this.client.call<CredentialSummary>('rrext_credentials', {
			subcommand: 'create',
			type,
			scope,
			name,
			fields: fields ?? {},
			secretFields,
			...(teamId !== undefined && { teamId }),
		});
	}

	/**
	 * Lists every connection the person can see, whatever its status: their own,
	 * their home team's, those of the teams they administer and the org's, with
	 * whether they may change each and how many node choices name it.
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
	 * fields, or enables or disables it. Their own needs no role,
	 * a team's `team.admin` on it, the org's an org admin; the server refuses
	 * any other with one message.
	 *
	 * @param credentialId - The credential's id, from {@link list}.
	 * @param changes - What changes; at least one.
	 * @returns The credential as it now is; it never carries a secret.
	 */
	async update(credentialId: string, changes: UpdateCredentialParams): Promise<CredentialRecord> {
		const { name, fields, secretFields, clearSecretFields, destination, status, scopesLoaded } = changes;
		return this.client.call<CredentialRecord>('rrext_credentials', {
			subcommand: 'update',
			credentialId,
			...(name !== undefined && { name }),
			...(fields !== undefined && { fields }),
			...(secretFields !== undefined && { secretFields }),
			...(clearSecretFields !== undefined && { clearSecretFields: [...clearSecretFields] }),
			...(destination !== undefined && { destination }),
			...(status !== undefined && { status }),
			...(scopesLoaded !== undefined && { scopesLoaded: [...scopesLoaded] }),
		});
	}

	/**
	 * Deletes a credential and every choice of it. The same roles as {@link update}.
	 *
	 * @param credentialId - The credential's id, from {@link list}.
	 */
	async delete(credentialId: string): Promise<void> {
		await this.client.call('rrext_credentials', { subcommand: 'delete', credentialId });
	}
}
