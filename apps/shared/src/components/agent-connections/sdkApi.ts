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
// AGENT CONNECTIONS — the seam over the client SDK
// =============================================================================
//
// What the connected client can already answer, it answers:
//   - context: the connection's account info (person, home team, team and
//     org admin roles: `team.admin`, `org.admin`);
//   - connectionTypes: the services catalog's `credentials` blocks;
//   - listConnections / create / update / delete / test (a saved one):
//     `client.credentials` (the `rrext_credentials` command).
// Everything else throws NotAvailableYetError, and the hosts' fallback lets
// the stand-in answer. A refusal of an operation the server HAS (a team
// connection for a team that is not the caller's home team, which the keyring
// cannot hold yet) is an ordinary Error, shown to the person, and never
// served by the stand-in: a connection must not be "saved" where nobody
// will find it again.
//
// Each answer is copied field by field, so nothing the seam does not name
// reaches the screens; the adapter logs nothing, so no secret can reach a
// console from here.
// =============================================================================

import type { ConnectResult, CreateCredentialParams, CredentialListFilter, CredentialRecord, CredentialSummary, CredentialTestResult, ServiceDefinitionsResponse, UpdateCredentialParams } from 'rocketride';

import { credentialFieldSchema, credentialTypeLabel, credentialsDeclOf } from '../node-config/credential-picker/model';
import { seamError } from '../node-config/credential-picker/sdkApi';
import { flattenLeaves, isFlagged } from '../node-config/model';
import { NotAvailableYetError } from './api';
import type { AgentConnectionsApi, IAgentConnectionsContext, IConnection, IConnectionType, ICreateConnectionInput, ITeamRef, LevelRef } from './api';

// =============================================================================
// TYPES
// =============================================================================

/**
 * The part of the client the adapter calls, named structurally so the
 * shell's client (root or realm) and a test's fake both fit.
 */
export interface IAgentConnectionsClient {
	/** The SDK's credentials namespace (management half). */
	readonly credentials: {
		/** Every credential the person can see. */
		list(filter?: CredentialListFilter): Promise<CredentialRecord[]>;
		/** Adds a credential. */
		create(params: CreateCredentialParams): Promise<CredentialSummary>;
		/** Changes a credential. */
		update(credentialId: string, changes: UpdateCredentialParams): Promise<CredentialRecord>;
		/** Deletes a credential. */
		delete(credentialId: string): Promise<void>;
		/** Tests a credential. */
		test(credentialId: string): Promise<CredentialTestResult>;
	};
	/** The signed-in identity, when there is one. */
	getAccountInfo(): ConnectResult | undefined;
	/** The services catalog, full definitions. */
	getServices(options: { definitions: true }): Promise<ServiceDefinitionsResponse>;
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * Runs one SDK call, rejecting with the seam's error when it fails.
 *
 * @param run - The call.
 * @returns What it resolved with.
 */
async function surfaced<T>(run: () => Promise<T>): Promise<T> {
	try {
		return await run();
	} catch (caught) {
		throw seamError(caught);
	}
}

/**
 * The caller, from the connection's account info: the home team is the first
 * of their team order; a team admin administers their team, a workspace
 * admin every team they belong to.
 *
 * @param info - The account info.
 * @returns The context.
 */
export function contextFromAccount(info: ConnectResult): IAgentConnectionsContext {
	// Step 1: the teams in the person's own order (the first is home)
	const org = info.organization;
	const teams = [...(org?.teams ?? [])];
	const order = info.teamOrder ?? [];
	teams.sort((a, b) => rank(order, a.id) - rank(order, b.id));
	const homeId = info.devTeam || order[0] || teams[0]?.id || '';
	const home = teams.find((team) => team.id === homeId);

	// Step 2: the roles: org.admin on the org, team.admin on a team (an org admin holds it everywhere)
	const workspaceAdmin = (org?.permissions ?? []).includes('org.admin');
	const administered: ITeamRef[] = teams.filter((team) => workspaceAdmin || team.permissions.includes('team.admin')).map((team) => ({ id: team.id, name: team.name }));

	return {
		user: { id: info.userId, name: info.displayName || info.preferredUsername || info.email || 'You' },
		homeTeam: home ? { id: home.id, name: home.name } : null,
		teamsAdministered: administered,
		workspace: { id: org?.id ?? '', name: org?.name ?? 'Workspace' },
		workspaceAdmin,
	};
}

/**
 * A team id's place in the person's order (unknown ids last, in listing order).
 *
 * @param order - The team order.
 * @param id - The team.
 * @returns Its rank.
 */
function rank(order: readonly string[], id: string): number {
	const index = order.indexOf(id);
	return index < 0 ? order.length : index;
}

/**
 * The credential types the catalog declares: one per type, from the first
 * service whose block resolves its fields.
 *
 * @param catalog - The full service definitions.
 * @returns The types, sorted by label.
 */
export function typesFromCatalog(catalog: ServiceDefinitionsResponse): IConnectionType[] {
	const byType = new Map<string, IConnectionType>();
	for (const definition of Object.values(catalog.services ?? {})) {
		// Step 1: only a service with a well-formed credentials block
		const decl = credentialsDeclOf(definition);
		if (!decl) continue;
		const fields = credentialFieldSchema(decl);
		const known = byType.get(decl.type);
		// Step 2: the first service wins, unless only a later one resolved the fields
		if (known && (known.fields || !fields)) continue;
		const block = (definition as Record<string, unknown>).credentials as Record<string, unknown>;
		const label = typeof block.label === 'string' && block.label ? block.label : credentialTypeLabel(decl.type);
		byType.set(decl.type, { type: decl.type, label, fields });
	}
	return [...byType.values()].sort((a, b) => a.label.localeCompare(b.label));
}

/**
 * A keyring record as the seam names it. The keyring does not say which
 * secret fields a record holds, so every secret field its type declares is
 * taken as held (the form shows it saved, with Replace).
 *
 * @param record - The SDK record.
 * @param homeTeamId - The caller's home team (a team record is always theirs today).
 * @param types - The types, for their secret fields.
 * @returns The connection.
 */
export function connectionFromRecord(record: CredentialRecord, homeTeamId: string, types: readonly IConnectionType[]): IConnection {
	// Step 1: the secret (and sign-in) fields the record's type declares, taken as held
	const fields = types.find((type) => type.type === record.type)?.fields ?? [];
	const secretPaths = flattenLeaves(fields)
		.filter((entry) => isFlagged(entry.property, 'secret') || entry.property.type === 'oauth2')
		.map((entry) => entry.path);
	// Step 2: the record field by field; a scope list is a grant only when it holds something
	return {
		id: record.id,
		type: record.type,
		name: record.name,
		level: levelOfScope(record.scope, homeTeamId),
		ownerName: record.scopeName,
		origin: record.origin,
		fields: { ...record.fields },
		secretsSet: secretPaths,
		...(record.scopes.length > 0 ? { grants: [...record.scopes] } : {}),
		status: record.status,
		canEdit: record.canEdit,
	};
}

/**
 * A keyring scope as a level.
 *
 * @param scope - The scope.
 * @param homeTeamId - The home team (the team a team scope means today).
 * @returns The level.
 */
function levelOfScope(scope: CredentialSummary['scope'], homeTeamId: string): LevelRef {
	if (scope === 'team') return { kind: 'team', teamId: homeTeamId };
	return scope === 'org' ? { kind: 'org' } : { kind: 'user' };
}

// =============================================================================
// FACTORY
// =============================================================================

/**
 * Creates the seam over a connected client.
 *
 * @param client - The connected client.
 * @returns The seam; methods the server cannot serve throw {@link NotAvailableYetError}.
 */
export function sdkAgentConnectionsApi(client: IAgentConnectionsClient): AgentConnectionsApi {
	// The catalog's types, read once per adapter (the catalog changes only with the engine)
	let typesOnce: Promise<IConnectionType[]> | null = null;
	const types = (): Promise<IConnectionType[]> => {
		typesOnce ??= surfaced(() => client.getServices({ definitions: true })).then(typesFromCatalog, (error: unknown) => {
			typesOnce = null;
			throw error;
		});
		return typesOnce;
	};

	/** The caller's home team id, '' without one. */
	const homeTeamId = (): string => {
		const info = client.getAccountInfo();
		return info ? (contextFromAccount(info).homeTeam?.id ?? '') : '';
	};

	return {
		async context() {
			// No identity on the connection: the server cannot say who is asking
			const info = client.getAccountInfo();
			if (!info) throw new NotAvailableYetError('context', 'Sign in to manage connections');
			return contextFromAccount(info);
		},

		connectionTypes: types,

		async listAgents() {
			throw new NotAvailableYetError('listAgents');
		},

		async setNodeChoices() {
			throw new NotAvailableYetError('setNodeChoices');
		},

		async listConnections() {
			// Every credential the person can see, each as a connection
			const [records, known] = await Promise.all([surfaced(() => client.credentials.list()), types()]);
			const home = homeTeamId();
			return records.map((record) => connectionFromRecord(record, home, known));
		},

		async createConnection(input: ICreateConnectionInput) {
			// Step 1: the keyring holds team connections for the caller's home team only
			const home = homeTeamId();
			if (input.level.kind === 'team' && input.level.teamId !== home) throw new Error('A connection for a team other than your home team cannot be added yet.');

			// Step 2: the input as the SDK takes it
			const params: CreateCredentialParams = { type: input.type, scope: input.level.kind, name: input.name, fields: input.fields, secretFields: input.secretFields, ...(input.origin !== undefined ? { origin: input.origin } : {}) };
			const summary = await surfaced(() => client.credentials.create(params));

			// Step 3: the summary as a connection; it holds the secrets just sent
			return { id: summary.id, type: summary.type, name: summary.name, level: levelOfScope(summary.scope, home), ownerName: summary.scopeName, origin: summary.origin, fields: { ...input.fields }, secretsSet: Object.keys(input.secretFields), status: summary.status, canEdit: true };
		},

		async updateConnection(connectionId, changes) {
			// Only the changes named; the keyring answers the record as it now is
			const params: UpdateCredentialParams = { ...(changes.name !== undefined ? { name: changes.name } : {}), ...(changes.fields !== undefined ? { fields: changes.fields } : {}), ...(changes.secretFields !== undefined ? { secretFields: changes.secretFields } : {}), ...(changes.origin !== undefined ? { origin: changes.origin } : {}) };
			const [record, known] = await Promise.all([surfaced(() => client.credentials.update(connectionId, params)), types()]);
			return connectionFromRecord(record, homeTeamId(), known);
		},

		async deleteConnection(connectionId) {
			await surfaced(() => client.credentials.delete(connectionId));
		},

		async testConnection(target) {
			// The keyring tests saved credentials only
			if (!('connectionId' in target)) throw new NotAvailableYetError('testConnection', 'A connection can be tested once it is added.');
			const result = await surfaced(() => client.credentials.test(target.connectionId));
			return { ok: result.ok, ...(result.available !== undefined ? { available: result.available } : {}), ...(result.message !== undefined ? { message: result.message } : {}) };
		},

		async allowAccess() {
			throw new NotAvailableYetError('allowAccess');
		},
	};
}
