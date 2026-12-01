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
// NODE-CONFIG CREDENTIALS — the in-memory stand-in for the keyring
// =============================================================================
//
// A CredentialsApi held in memory, for tests and for a host with no server.
// It follows the server's rules where the picker can see them: picks are
// keyed (project id, node id) for the one person using it; a node is
// satisfied only by a pick of the credential type it asks with; a pick
// approves the node's scopes as they are at that moment, so a node that later
// asks for more reports `scope_upgrade` until it is picked again; a name must
// pass the keyring's rule; the origin is the one the input names; secrets are
// kept apart and never returned.
//
// It learns a node's type and scopes only through `declareNode`, which is not
// part of the seam: the server reads them from the pipeline itself. An
// undeclared node has no scopes, so it is never in `scope_upgrade`.
// =============================================================================

import type { CreateCredentialInput, CredentialScope, CredentialSummary, CredentialTestResult, CredentialsApi, NodeCredentialState } from './api';
import { credentialNameProblem } from './model';

// =============================================================================
// TYPES
// =============================================================================

/** The names the stand-in gives the owners of new credentials. */
export interface IMemoryOwnerNames {
	/** The person's own name (`scopeName` of a `user` credential). */
	user: string;
	/** The person's team. */
	team: string;
	/** The org. */
	org: string;
}

/** Options for {@link createMemoryCredentialsApi}. */
export interface IMemoryCredentialsOptions {
	/** Credentials present from the start, in any order. */
	credentials?: CredentialSummary[];
	/** Owner names for credentials the stand-in creates. */
	owners?: Partial<IMemoryOwnerNames>;
	/** The test a credential runs; by default every credential passes. */
	test?: (credential: CredentialSummary) => CredentialTestResult;
}

/** The stand-in: the seam plus the declarations the server would read from the pipeline. */
export interface MemoryCredentialsApi extends CredentialsApi {
	/**
	 * Declares a node's credential type and its current scopes, as the server
	 * would resolve them from the `.pipe` and services.json.
	 *
	 * @param projectId - The pipeline's `.pipe` project id.
	 * @param nodeId - The node's component id.
	 * @param type - The credential type the node declares.
	 * @param scopes - The scopes the node's config asks for now.
	 */
	declareNode(projectId: string, nodeId: string, type: string, scopes?: string[]): void;
	/**
	 * The secret fields a credential was created with (tests prove they were kept apart).
	 *
	 * @param credentialId - The credential's id.
	 * @returns The secret fields, or undefined for an unknown id.
	 */
	secretsOf(credentialId: string): Record<string, string> | undefined;
}

/** One pick: the credential and the scopes approved with it. */
interface IMemoryPick {
	credentialId: string;
	approved: string[];
}

/** One stored credential: its summary and the fields the summary never shows. */
interface IMemoryRow {
	summary: CredentialSummary;
	fields: Record<string, unknown>;
	secretFields: Record<string, string>;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The order `usable` lists owners in: the person's own, then teams, then the org. */
const SCOPE_ORDER: Record<CredentialScope, number> = { user: 0, team: 1, org: 2 };

/** Owner names when the host gives none. */
const DEFAULT_OWNERS: IMemoryOwnerNames = { user: 'You', team: 'Team', org: 'Org' };

// =============================================================================
// FACTORY
// =============================================================================

/**
 * Creates an in-memory keyring behind the {@link CredentialsApi} seam.
 *
 * @param options - Seed credentials, owner names and the test to run.
 * @returns The stand-in.
 */
export function createMemoryCredentialsApi(options: IMemoryCredentialsOptions = {}): MemoryCredentialsApi {
	// Rows by id; seeded ones have no fields or secrets of their own
	const rows = new Map<string, IMemoryRow>();
	for (const summary of options.credentials ?? []) rows.set(summary.id, { summary: { ...summary }, fields: {}, secretFields: {} });

	// Picks and node declarations, both keyed (project id, node id)
	const picks = new Map<string, IMemoryPick>();
	const nodes = new Map<string, { type: string; scopes: string[] }>();
	const owners: IMemoryOwnerNames = { ...DEFAULT_OWNERS, ...options.owners };
	let nextId = 1;

	/** The map key of one (project id, node id) pair; NUL cannot occur in either. */
	const keyOf = (projectId: string, nodeId: string): string => `${projectId}\u0000${nodeId}`;

	/** The node's declared scopes, empty for a node never declared. */
	const scopesOf = (projectId: string, nodeId: string): string[] => nodes.get(keyOf(projectId, nodeId))?.scopes ?? [];

	return {
		async usable(type) {
			// Every row of the type, own first, then teams, then the org; a
			// stable sort keeps the order they were added in within one owner
			return [...rows.values()]
				.map((row) => row.summary)
				.filter((summary) => summary.type === type)
				.sort((left, right) => SCOPE_ORDER[left.scope] - SCOPE_ORDER[right.scope])
				.map((summary) => ({ ...summary }));
		},

		async state(projectId, nodeId, type): Promise<NodeCredentialState> {
			// The node's declared scopes, and the credential this person picked for it
			const declared = nodes.get(keyOf(projectId, nodeId));
			const scopes = [...(declared?.scopes ?? [])];
			const pick = picks.get(keyOf(projectId, nodeId));
			const picked = pick ? rows.get(pick.credentialId)?.summary : undefined;

			// Nothing picked, the picked credential is gone, or it is of another type than
			// the node asks with: missing, as the server answers for a pick it cannot use
			if (!pick || !picked || picked.type !== type) return { nodeId, type, scopes, state: 'missing' };

			// A scope the pick did not approve is an upgrade the person must allow
			const upgrade = scopes.some((scope) => !pick.approved.includes(scope));
			return { nodeId, type, pickId: picked.id, scopes, state: upgrade ? 'scope_upgrade' : 'satisfied' };
		},

		async pick(projectId, nodeId, credentialId) {
			// Only an existing credential of the node's type may be picked
			const row = rows.get(credentialId);
			if (!row) throw new Error(`No credential ${credentialId}`);
			const declared = nodes.get(keyOf(projectId, nodeId));
			if (declared && declared.type !== row.summary.type) throw new Error(`${row.summary.name} is a ${row.summary.type} credential; this node needs ${declared.type}`);

			// The pick approves the node's scopes as they are now
			picks.set(keyOf(projectId, nodeId), { credentialId, approved: scopesOf(projectId, nodeId) });
		},

		async create(input: CreateCredentialInput) {
			// The name people choose by must be there, and pass the keyring's rule
			const name = input.name.trim();
			if (!name) throw new Error('A credential needs a name');
			const problem = credentialNameProblem(name);
			if (problem) throw new Error(`The credential name ${problem}`);

			// A fresh id: the next free one, so a seeded credential's id is never reused
			let id = `mem-${nextId++}`;
			while (rows.has(id)) id = `mem-${nextId++}`;
			// The origin is the one the input names, as the server stores it; none leaves it empty
			const summary: CredentialSummary = { id, scope: input.scope, scopeName: owners[input.scope], type: input.type, name, origin: input.origin ?? '', status: 'active' };

			// Fields and secrets are kept apart, and the summary returned carries neither
			rows.set(summary.id, { summary, fields: { ...input.fields }, secretFields: { ...input.secretFields } });
			return { ...summary };
		},

		async test(credentialId) {
			// An unknown credential fails its test; a known one runs the host's check, or passes
			const row = rows.get(credentialId);
			if (!row) return { ok: false, message: `No credential ${credentialId}` };
			return options.test ? options.test({ ...row.summary }) : { ok: true, available: true, message: 'Saved. No server here to test it against.' };
		},

		declareNode(projectId, nodeId, type, scopes = []) {
			// A node that now needs another type is another credential's node: its pick goes.
			// Scopes alone changing keeps the pick, so the node can report scope_upgrade
			const key = keyOf(projectId, nodeId);
			const previous = nodes.get(key);
			if (previous && previous.type !== type) picks.delete(key);
			nodes.set(key, { type, scopes: [...scopes] });
		},

		secretsOf(credentialId) {
			const row = rows.get(credentialId);
			return row ? { ...row.secretFields } : undefined;
		},
	};
}
