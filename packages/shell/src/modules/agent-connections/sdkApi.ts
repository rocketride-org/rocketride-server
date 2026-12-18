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
// Every operation of the seam is one subcommand of the server's
// `rrext_credentials` command, reached through `client.credentials`:
//   - context            → `context`  (who the caller is to these screens);
//   - connectionTypes    → `types`    (the credential types and their fields);
//   - listAgents         → `agents`   (credentialed nodes and their choices);
//   - setNodeChoices     → `choose`;
//   - listConnections    → `list`     (with `scopeId`, `usedBy`, `canEdit`);
//   - getConnection      → `get`      (one, with `secretFieldsHeld` or `heldUnknown`);
//   - create / update / delete / test (a saved one) / allowAccess → `create`,
//     `update`, `delete`, `test`, `allow`.
// A refusal is the server's answer: an ordinary Error, shown to the person.
//
// WHAT THE SERVER DOES NOT ANSWER, and the screens therefore leave blank:
//   - `secretHint` (the last characters of a key) and `account` (who a
//     sign-in signed in as): never set here;
//   - `lastTest`: the keyring keeps no test result, so a row's dot says
//     Active, Disabled, Needs a new sign-in or, for a connection with a
//     `problem`, why it cannot be used;
//   - which secret fields a connection holds: a listing opens no secret, so
//     every secret field its TYPE declares is taken as held (the form shows
//     it saved, with Replace);
//   - a test of a connection not added yet: answered here as "no test".
//
// Each answer is copied field by field, so nothing the seam does not name
// reaches the screens; the adapter logs nothing, so no secret can reach a
// console from here.
// =============================================================================

import type { AgentConnections, ConnectionsContext, CreateCredentialParams, CredentialListFilter, CredentialRecord, CredentialSummary, CredentialTestResult, CredentialTypeInfo, NodeChoiceChange, NodeChoices, ServiceProperty, UpdateCredentialParams } from 'rocketride';
import { flattenLeaves, isFlagged } from '../../components/node-config/model';

import { seamError } from './connectionForm';
import type { AgentConnectionsApi, IAgent, IAgentConnectionsContext, IConnection, IConnectionType, ICreateConnectionInput, INodeChoices, LevelRef } from './api';

// =============================================================================
// TYPES
// =============================================================================

/**
 * The part of the client the adapter calls, named structurally so the
 * shell's client (root or realm) and a test's fake both fit.
 */
export interface IAgentConnectionsClient {
	/** The SDK's credentials namespace (`rrext_credentials`). */
	readonly credentials: {
		/** Who the caller is to the screens. */
		context(): Promise<ConnectionsContext>;
		/** The credential types. */
		types(): Promise<CredentialTypeInfo[]>;
		/** The agents with a credentialed node. */
		agents(): Promise<AgentConnections[]>;
		/** Sets or clears one node's choices. */
		choose(agentKey: string, nodeId: string, changes: NodeChoiceChange[]): Promise<NodeChoices>;
		/** Adds scopes to what a connection allows. */
		allow(credentialId: string, scopes: string[]): Promise<CredentialRecord>;
		/** Every credential the person can see. */
		list(filter?: CredentialListFilter): Promise<CredentialRecord[]>;
		/** One credential, with which secret fields it holds; an SDK of an earlier release has none. */
		get?(credentialId: string): Promise<CredentialRecord>;
		/** Adds a credential. */
		create(params: CreateCredentialParams): Promise<CredentialSummary>;
		/** Changes a credential. */
		update(credentialId: string, changes: UpdateCredentialParams): Promise<CredentialRecord>;
		/** Deletes a credential. */
		delete(credentialId: string): Promise<void>;
		/** Tests a credential. */
		test(credentialId: string, scopes?: string[], node?: string): Promise<CredentialTestResult>;
	};
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The field a type with scopes lists what a connection allows in; the server keeps it as the row's scopes. */
const SCOPES_FIELD = 'scopes';

/** What a test of a connection not added yet answers: the keyring tests saved credentials only. */
const TEST_ONCE_ADDED = 'A connection can be tested once it is added.';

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
 * The server's context as the seam names it.
 *
 * @param context - The SDK's answer.
 * @returns The caller.
 */
export function contextFromServer(context: ConnectionsContext): IAgentConnectionsContext {
	return {
		user: { id: context.user.id, name: context.user.name },
		homeTeam: context.homeTeam ? { id: context.homeTeam.id, name: context.homeTeam.name } : null,
		teamsAdministered: context.teamsAdministered.map((team) => ({ id: team.id, name: team.name })),
		workspace: { id: context.workspace.id, name: context.workspace.name },
		workspaceAdmin: context.workspaceAdmin === true,
	};
}

/**
 * The server's credential types as the seam names them. The fields are the
 * engine's resolved property definitions (each with its `name` and `path`),
 * which is what the node-config form draws from. The sending fields ride
 * along when the server answers them (a server before them answers none).
 *
 * @param types - The SDK's answer.
 * @returns The types.
 */
export function typesFromServer(types: readonly CredentialTypeInfo[]): IConnectionType[] {
	return types.map((info) => ({
		type: info.type,
		label: info.label || info.type,
		fields: info.fields as unknown as ServiceProperty[],
		...(Array.isArray(info.sendingFields) ? { sendingFields: [...info.sendingFields] } : {}),
		...(info.scopePatterns === true ? { scopePatterns: true } : {}),
	}));
}

/**
 * The server's choices as the seam names them.
 *
 * @param choices - One node's choices.
 * @returns A copy, a level that chose none absent.
 */
function choicesFromServer(choices: NodeChoices): INodeChoices {
	return { ...(choices.user ? { user: choices.user } : {}), teams: { ...(choices.teams ?? {}) }, ...(choices.org ? { org: choices.org } : {}) };
}

/**
 * The server's agents as the seam names them.
 *
 * @param agents - The SDK's answer.
 * @returns The agents, each node with what it needs and its choices.
 */
export function agentsFromServer(agents: readonly AgentConnections[]): IAgent[] {
	return agents.map((agent) => ({
		key: agent.key,
		name: agent.name,
		// The node's component only when the server records one: a Test for the node then checks what it needs
		nodes: agent.nodes.map((node) => ({
			nodeId: node.nodeId,
			title: node.title,
			type: node.type,
			scopes: [...(node.scopes ?? [])],
			choices: choicesFromServer(node.choices),
			...(node.provider ? { provider: node.provider } : {}),
		})),
	}));
}

/**
 * A keyring owner as a level: a team's is the team its `scopeId` names.
 *
 * @param scope - The owner's kind.
 * @param scopeId - The owner's id.
 * @returns The level.
 */
function levelOfScope(scope: CredentialSummary['scope'], scopeId: string): LevelRef {
	if (scope === 'team') return { kind: 'team', teamId: scopeId };
	return scope === 'org' ? { kind: 'org' } : { kind: 'user' };
}

/**
 * The secret (and sign-in) fields a type declares, by path. The keyring does
 * not say which a connection holds, so they are taken as held.
 *
 * @param type - The credential type.
 * @param types - The types.
 * @returns The paths.
 */
function secretPathsOf(type: string, types: readonly IConnectionType[]): string[] {
	const fields = types.find((candidate) => candidate.type === type)?.fields ?? [];
	return flattenLeaves(fields)
		.filter((entry) => isFlagged(entry.property, 'secret') || entry.property.type === 'oauth2')
		.map((entry) => entry.path);
}

/**
 * A keyring record as the seam names it. `grants` is always what the server
 * says the connection allows (its scopes): a connection that lists none
 * allows none, which is the rule a run is held to.
 *
 * @param record - The SDK record.
 * @param types - The types, for their secret fields.
 * @returns The connection.
 */
export function connectionFromRecord(record: CredentialRecord, types: readonly IConnectionType[]): IConnection {
	return {
		id: record.id,
		type: record.type,
		name: record.name,
		level: levelOfScope(record.scope, record.scopeId),
		ownerName: record.scopeName,
		origin: record.origin,
		fields: { ...record.fields },
		// The type's declared secrets: the server refuses a secret name its type does not declare,
		// and a create without a required one, so a record holds no other name and every required one
		secretsSet: secretPathsOf(record.type, types),
		grants: [...(record.scopes ?? [])],
		status: record.status,
		...problemOf(record),
		...warningsOf(record),
		...(record.usedBy !== undefined ? { usedBy: record.usedBy } : {}),
		canEdit: record.canEdit,
		// A `get` answer says which secret fields it holds, or why it cannot; a listing says neither
		...(record.secretFieldsHeld !== undefined ? { secretFieldsHeld: [...record.secretFieldsHeld] } : {}),
		...(record.heldUnknown ? { heldUnknown: true as const, ...(record.heldUnknownReason !== undefined ? { heldUnknownReason: record.heldUnknownReason } : {}) } : {}),
	};
}

/**
 * Why a listed connection cannot be used though active (R198: one saved
 * before its type, whose address the type no longer takes), as the server
 * words it. Read as text only, so an answer without it, or with anything
 * else there, carries none.
 *
 * @param record - The SDK record.
 * @returns `{ problem }`, or nothing.
 */
function problemOf(record: CredentialRecord): { problem?: string } {
	const problem = record.problem;
	return typeof problem === 'string' && problem.trim().length > 0 ? { problem } : {};
}

/**
 * What a save's answer said its fields ask for that its node will not do,
 * read as text only: an answer without them, or with anything else there,
 * carries none.
 *
 * @param answer - The create or update answer.
 * @returns The warnings, when there is one.
 */
function warningsOf(answer: { warnings?: unknown }): { warnings?: string[] } {
	const given = answer.warnings;
	const warnings = Array.isArray(given) ? given.filter((one): one is string => typeof one === 'string' && one.trim().length > 0) : [];
	return warnings.length > 0 ? { warnings } : {};
}

/**
 * The scopes a create sent among its fields (a type with scopes), as names.
 *
 * @param fields - The non-secret fields sent.
 * @returns The names; none when the fields list none.
 */
function scopesSent(fields: Record<string, unknown>): string[] {
	const listed = fields[SCOPES_FIELD];
	return Array.isArray(listed) ? listed.filter((scope): scope is string => typeof scope === 'string') : [];
}

// =============================================================================
// FACTORY
// =============================================================================

/**
 * Creates the seam over a connected client.
 *
 * @param client - The connected client.
 * @returns The seam, every operation served by the server.
 */
export function sdkAgentConnectionsApi(client: IAgentConnectionsClient): AgentConnectionsApi {
	// The types, read once per adapter (they change only with the engine); a failed read is asked again
	let typesOnce: Promise<IConnectionType[]> | null = null;
	const types = (): Promise<IConnectionType[]> => {
		typesOnce ??= surfaced(() => client.credentials.types()).then(typesFromServer, (error: unknown) => {
			typesOnce = null;
			throw error;
		});
		return typesOnce;
	};

	return {
		async context() {
			return contextFromServer(await surfaced(() => client.credentials.context()));
		},

		connectionTypes: types,

		async listAgents() {
			return agentsFromServer(await surfaced(() => client.credentials.agents()));
		},

		async setNodeChoices(agentKey, nodeId, changes) {
			// One change per level; the server refuses a level or a connection that is not the caller's
			await surfaced(() => client.credentials.choose(agentKey, nodeId, changes));
		},

		async listConnections() {
			// Every credential the person can see, each as a connection
			const [records, known] = await Promise.all([surfaced(() => client.credentials.list()), types()]);
			return records.map((record) => connectionFromRecord(record, known));
		},

		async getConnection(connectionId: string) {
			// One credential, with the names of the secret fields it holds (or why that is not known). An SDK
			// without get answers the listed row, which names none held, so the form offers no Remove
			const get = client.credentials.get?.bind(client.credentials);
			if (!get) {
				const [records, known] = await Promise.all([surfaced(() => client.credentials.list()), types()]);
				const record = records.find((row) => row.id === connectionId);
				if (!record) throw new Error('No credential with that id is yours to use');
				return connectionFromRecord(record, known);
			}
			const [record, known] = await Promise.all([surfaced(() => get(connectionId)), types()]);
			return connectionFromRecord(record, known);
		},

		async createConnection(input: ICreateConnectionInput) {
			// Step 1: the input as the SDK takes it; a team level names its team
			const params: CreateCredentialParams = {
				type: input.type,
				scope: input.level.kind,
				...(input.level.kind === 'team' ? { teamId: input.level.teamId } : {}),
				name: input.name,
				fields: input.fields,
				secretFields: input.secretFields,
			};
			const summary = await surfaced(() => client.credentials.create(params));

			// Step 2: the summary as a connection; it holds the secrets and allows the scopes just sent
			return {
				id: summary.id,
				type: summary.type,
				name: summary.name,
				level: levelOfScope(summary.scope, summary.scopeId),
				ownerName: summary.scopeName,
				origin: summary.origin,
				fields: { ...input.fields },
				secretsSet: Object.keys(input.secretFields),
				grants: scopesSent(input.fields),
				status: summary.status,
				...warningsOf(summary),
				canEdit: true,
			};
		},

		async updateConnection(connectionId, changes) {
			// Only the changes named; the keyring answers the record as it now is
			const params: UpdateCredentialParams = {
				...(changes.name !== undefined ? { name: changes.name } : {}),
				...(changes.fields !== undefined ? { fields: changes.fields } : {}),
				...(changes.secretFields !== undefined ? { secretFields: changes.secretFields } : {}),
				// Held optional secret fields removed, by name
				...(changes.clearSecretFields !== undefined ? { clearSecretFields: [...changes.clearSecretFields] } : {}),
				// Where the person sees the key go, beside it
				...(changes.destination !== undefined ? { destination: { ...changes.destination } } : {}),
				// What the form loaded: the server applies only this save's scope changes
				...(changes.scopesLoaded !== undefined ? { scopesLoaded: [...changes.scopesLoaded] } : {}),
			};
			const [record, known] = await Promise.all([surfaced(() => client.credentials.update(connectionId, params)), types()]);
			return connectionFromRecord(record, known);
		},

		async deleteConnection(connectionId) {
			await surfaced(() => client.credentials.delete(connectionId));
		},

		async testConnection(target) {
			// The keyring tests saved credentials only: one not added yet has no test (never a failure)
			if (!('connectionId' in target)) return { ok: false, available: false, message: TEST_ONCE_ADDED };
			const result = await surfaced(() => client.credentials.test(target.connectionId, target.scopes, target.node));
			// Each target's and tier's outcome rides along: a node's Test shows them one by one
			const results = result.results?.map((row) => ({
				...(row.scope !== undefined ? { scope: row.scope } : {}),
				...(row.tier !== undefined ? { tier: row.tier } : {}),
				ok: row.ok,
				message: row.message,
				...(row.pgvector !== undefined ? { pgvector: row.pgvector } : {}),
			}));
			return {
				ok: result.ok,
				...(result.available !== undefined ? { available: result.available } : {}),
				...(result.message !== undefined ? { message: result.message } : {}),
				...(results && results.length > 0 ? { results } : {}),
			};
		},

		async allowAccess(connectionId, scopes) {
			// What the node needs is added to what the connection allows; nothing is removed
			const [record, known] = await Promise.all([surfaced(() => client.credentials.allow(connectionId, scopes)), types()]);
			return connectionFromRecord(record, known);
		},
	};
}
