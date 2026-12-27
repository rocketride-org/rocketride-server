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
//   - context            → `context` (the caller, their teams, the workspace);
//   - connectionTypes    → `types`   (the credential types, their fields and
//     the settings a connection of each narrows);
//   - listConnections    → `list`    (every connection the caller can see,
//     with `canEdit` and `used`);
//   - getConnection      → `get`     (one, with `secretFieldsHeld` or `heldUnknown`);
//   - create / update / delete / test (a saved one) → `create`, `update`,
//     `delete`, `test`.
// The server looks names up; nothing here works out which connection a name
// finds beyond reading `used`. A refusal is the server's answer: an ordinary
// Error, shown to the person.
//
// What a connection allows travels as `scopes` on its own, a map by the node
// setting it narrows, never among the fields. A test of a connection not added yet is answered here as "no test":
// the keyring tests saved credentials only.
//
// Each answer is copied field by field, so nothing the seam does not name
// reaches the screens; the adapter logs nothing, so no secret can reach a
// console from here.
// =============================================================================

import type { ConnectionsContext, CreateCredentialParams, CredentialRecord, CredentialSummary, CredentialTestResult, CredentialTypeInfo, CredentialTypeScope, ServiceProperty, UpdateCredentialParams } from 'rocketride';

import { seamError } from './connectionForm';
import type { AgentConnectionsApi, IAgentConnectionsContext, IConnectionRecord, IConnectionType, ICreateConnectionInput, LevelRef } from './api';
import { scopesCopy } from './model';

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
		/** Who the caller is to the connection screens. */
		context(): Promise<ConnectionsContext>;
		/** The credential types. */
		types(): Promise<CredentialTypeInfo[]>;
		/** Every connection the caller can see. */
		list(): Promise<CredentialRecord[]>;
		/** One credential, with which secret fields it holds. */
		get(credentialId: string): Promise<CredentialRecord>;
		/** Adds a credential. */
		create(params: CreateCredentialParams): Promise<CredentialSummary>;
		/** Changes a credential. */
		update(credentialId: string, changes: UpdateCredentialParams): Promise<CredentialRecord>;
		/** Deletes a credential. */
		delete(credentialId: string): Promise<void>;
		/** Tests a credential. */
		test(credentialId: string): Promise<CredentialTestResult>;
	};
	/** The account the client signed in with: its server's capability tags (`oss` on the open-source server). */
	getAccountInfo?(): { capabilities?: readonly string[] } | undefined;
}

// =============================================================================
// CONSTANTS
// =============================================================================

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
 * The settings a type narrows, copied to the last choice, so nothing the
 * caller holds shares them.
 *
 * @param scopes - The type's settings, as the server describes them.
 * @returns Their copy.
 */
function typeScopesCopy(scopes: readonly CredentialTypeScope[]): CredentialTypeScope[] {
	return scopes.map((scope) => ({
		field: scope.field,
		kind: scope.kind,
		title: scope.title,
		...(Array.isArray(scope.choices) ? { choices: scope.choices.map((choice) => ({ value: choice.value, title: choice.title, service: choice.service, serviceTitle: choice.serviceTitle, ...(choice.serviceKind ? { serviceKind: choice.serviceKind } : {}), ...(choice.deprecated ? { deprecated: true } : {}) })) } : {}),
		...(typeof scope.min === 'number' ? { min: scope.min } : {}),
		...(typeof scope.max === 'number' ? { max: scope.max } : {}),
		...(scope.segment === true ? { segment: true } : {}),
		...(scope.typed === true ? { typed: true } : {}),
	}));
}

/**
 * The server's credential types as the seam names them. The fields are the
 * engine's resolved property definitions (each with its `name` and `path`),
 * which is what the node-config form draws from; the settings a connection
 * of the type narrows ride along as `scopes`.
 *
 * @param types - The SDK's answer.
 * @returns The types.
 */
export function typesFromServer(types: readonly CredentialTypeInfo[]): IConnectionType[] {
	return types.map((info) => ({
		type: info.type,
		label: info.label || info.type,
		standardName: typeof info.standardName === 'string' && info.standardName.length > 0 ? info.standardName : null,
		fields: info.fields as unknown as ServiceProperty[],
		...(Array.isArray(info.sendingFields) ? { sendingFields: [...info.sendingFields] } : {}),
		...(Array.isArray(info.scopes) ? { scopes: typeScopesCopy(info.scopes) } : {}),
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
 * Why a listed connection cannot be used though active, as the server words
 * it; read as text only.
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
 * read as text only.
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
 * Which write of a connection an answer is (its `revision`), read as text only.
 *
 * @param answer - The list, get, create or update answer.
 * @returns `{ revision }`, when the answer carries one.
 */
function revisionOf(answer: object): { revision?: string } {
	const given = (answer as { revision?: unknown }).revision;
	return typeof given === 'string' && given.length > 0 ? { revision: given } : {};
}

/**
 * A keyring record as the seam names it.
 *
 * @param record - The SDK record.
 * @returns The connection.
 */
export function connectionFromRecord(record: CredentialRecord): IConnectionRecord {
	return {
		id: record.id,
		type: record.type,
		name: record.name,
		level: levelOfScope(record.scope, record.scopeId),
		ownerName: record.scopeName,
		status: record.status,
		fields: { ...record.fields },
		scopes: scopesCopy(record.scopes),
		canEdit: record.canEdit === true,
		used: record.used === true,
		...problemOf(record),
		...warningsOf(record),
		// Which write of it this is: a save sends it back, so another's save since is not overwritten unseen
		...revisionOf(record),
		// A `get` answer says which secret fields it holds, or why it cannot; a listing says neither
		...(record.secretFieldsHeld !== undefined ? { secretFieldsHeld: [...record.secretFieldsHeld] } : {}),
		...(record.heldUnknown ? { heldUnknown: true as const, ...(record.heldUnknownReason !== undefined ? { heldUnknownReason: record.heldUnknownReason } : {}) } : {}),
	};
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
			const caller = contextFromServer(await surfaced(() => client.credentials.context()));
			// The open-source server says so in the account the client signed in with
			return client.getAccountInfo?.()?.capabilities?.includes('oss') ? { ...caller, openSource: true } : caller;
		},

		connectionTypes: types,

		async listConnections() {
			return (await surfaced(() => client.credentials.list())).map(connectionFromRecord);
		},

		async getConnection(connectionId: string) {
			return connectionFromRecord(await surfaced(() => client.credentials.get(connectionId)));
		},

		async createConnection(input: ICreateConnectionInput) {
			// Step 1: the input as the SDK takes it; a team level names its team, what it allows rides on its own
			const params: CreateCredentialParams = {
				type: input.type,
				scope: input.level.kind,
				...(input.level.kind === 'team' ? { teamId: input.level.teamId } : {}),
				name: input.name,
				fields: input.fields,
				secretFields: input.secretFields,
				...(input.scopes !== undefined ? { scopes: scopesCopy(input.scopes) } : {}),
			};
			const summary = await surfaced(() => client.credentials.create(params));

			// Step 2: the summary as a connection: the fields just sent, and what the server says it allows
			return {
				id: summary.id,
				type: summary.type,
				name: summary.name,
				level: levelOfScope(summary.scope, summary.scopeId),
				ownerName: summary.scopeName,
				status: summary.status,
				fields: { ...input.fields },
				scopes: scopesCopy(summary.scopes ?? input.scopes),
				canEdit: summary.canEdit === true,
				used: summary.used === true,
				...warningsOf(summary),
				...revisionOf(summary),
			};
		},

		async updateConnection(connectionId, changes) {
			// Only the changes named; the keyring answers the record as it now is
			const params: UpdateCredentialParams = {
				...(changes.name !== undefined ? { name: changes.name } : {}),
				...(changes.fields !== undefined ? { fields: changes.fields } : {}),
				...(changes.secretFields !== undefined ? { secretFields: changes.secretFields } : {}),
				...(changes.clearSecretFields !== undefined ? { clearSecretFields: [...changes.clearSecretFields] } : {}),
				...(changes.destination !== undefined ? { destination: { ...changes.destination } } : {}),
				...(changes.scopes !== undefined ? { scopes: scopesCopy(changes.scopes) } : {}),
				...(changes.status !== undefined ? { status: changes.status } : {}),
				...(changes.revision !== undefined ? { revision: changes.revision } : {}),
			};
			return connectionFromRecord(await surfaced(() => client.credentials.update(connectionId, params)));
		},

		async deleteConnection(connectionId) {
			await surfaced(() => client.credentials.delete(connectionId));
		},

		async testConnection(target) {
			// The keyring tests saved credentials only: one not added yet has no test (never a failure)
			if (!('connectionId' in target)) return { ok: false, available: false, message: TEST_ONCE_ADDED };
			const result = await surfaced(() => client.credentials.test(target.connectionId));
			// Each target's and tier's outcome rides along
			const results = result.results?.map((row) => ({
				...(row.scope !== undefined ? { scope: row.scope } : {}),
				...(row.tier !== undefined ? { tier: row.tier } : {}),
				ok: row.ok,
				message: row.message,
				...(row.pgvector !== undefined ? { pgvector: row.pgvector } : {}),
			}));
			return {
				ok: result.ok,
				available: result.available,
				...(result.message !== undefined ? { message: result.message } : {}),
				...(results && results.length > 0 ? { results } : {}),
			};
		},
	};
}
