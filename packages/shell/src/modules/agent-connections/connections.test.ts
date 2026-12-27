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

/**
 * node:test suite for what the client tells about a node's connection without
 * a run: whether a node takes one (`takesConnection`, the service's
 * credentials block and its `when`), the connection a name finds
 * (`findConnection`), what stops it serving the node (`connectionProblem`)
 * and the name a dropped node gets (`initialConnection`), each for a node
 * that takes only some credential modes too. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { ServiceCredentials, ServiceProperty } from 'rocketride';

import type { IConnection, IConnectionType } from './api';
import { allowedValuesOf, availableOfType, connectionProblem, connectionWithType, findConnection, inCredentialModes, initialConnection, modeProblem, nameKey, ownerWords, takesConnection } from './connections';
import type { ServiceWithCredentials } from './connections';

// =============================================================================
// FIXTURES
// =============================================================================

/**
 * A connection, with what a test does not care about filled in.
 *
 * @param parts - What differs.
 * @returns The connection.
 */
function connection(parts: Partial<IConnection> & Pick<IConnection, 'id' | 'name'>): IConnection {
	return { type: 'mysql', level: { kind: 'user' }, ownerName: 'Rod', status: 'active', fields: {}, scopes: {}, canEdit: true, used: true, ...parts };
}

/** The person's own Sales DB, overriding the workspace's of the same name; the team's Corp MySQL. */
const MINE = connection({ id: 'm1', name: 'Sales DB' });
const ORG_SALES = connection({ id: 'o1', name: 'sales db', level: { kind: 'org' }, ownerName: 'acme', canEdit: false, used: false });
const TEAM_CORP = connection({ id: 't1', name: 'Corp MySQL', level: { kind: 'team', teamId: 'dev' }, ownerName: 'Development', canEdit: false });
const LIST = [ORG_SALES, MINE, TEAM_CORP];

/** A MySQL node's service: a credentials block, taken always. */
const MYSQL = { credentials: { type: 'mysql', label: 'MySQL' } as ServiceCredentials };

/** A node that takes a connection only in its API-key mode, or when no mode is set. */
const KEYED = { credentials: { type: 'mysql', label: 'MySQL', when: { auth: ['apikey', null] } } as ServiceCredentials };

/** The type, with its standard name. */
const MYSQL_TYPE: IConnectionType = { type: 'mysql', label: 'MySQL', standardName: 'Sales DB', fields: [] };

// =============================================================================
// NAMES
// =============================================================================

test('a name is compared as the keyring compares it: spaces collapsed, case ignored', () => {
	assert.equal(nameKey('  Sales   DB '), 'sales db');
	assert.equal(nameKey('SALES DB'), nameKey('sales db'));
});

test('whose a connection is reads mine, the team or the workspace', () => {
	assert.deepEqual([ownerWords(MINE), ownerWords(TEAM_CORP), ownerWords(ORG_SALES)], ['mine', 'Development', 'acme']);
});

// =============================================================================
// findConnection
// =============================================================================

test('findConnection ignores case and returns the row the name finds for the person', () => {
	assert.equal(findConnection(LIST, 'mysql', 'SALES db'), MINE);
	assert.equal(findConnection(LIST, 'mysql', 'corp mysql'), TEAM_CORP);
});

test('findConnection finds nothing for no name, another type, or a row the person does not use', () => {
	assert.equal(findConnection(LIST, 'mysql', undefined), undefined);
	assert.equal(findConnection(LIST, 'postgres', 'Sales DB'), undefined);
	assert.equal(findConnection([ORG_SALES], 'mysql', 'Sales DB'), undefined);
});

// =============================================================================
// takesConnection
// =============================================================================

test('takesConnection: a node whose service has no credentials block takes none', () => {
	assert.equal(takesConnection({}, {}), false);
	assert.equal(takesConnection(undefined, {}), false);
});

test('takesConnection: a block with no when is always taken', () => {
	assert.equal(takesConnection(MYSQL, {}), true);
});

test('takesConnection: a when that holds, and one that does not', () => {
	assert.equal(takesConnection(KEYED, { auth: 'apikey' }), true);
	assert.equal(takesConnection(KEYED, { auth: 'none' }), false);
});

test('takesConnection: null in a when is a setting absent or empty', () => {
	assert.equal(takesConnection(KEYED, {}), true);
	assert.equal(takesConnection(KEYED, { auth: '  ' }), true);
	const onlySet = { credentials: { type: 'mysql', when: { auth: ['apikey'] } } as ServiceCredentials };
	assert.equal(takesConnection(onlySet, {}), false);
});

test('takesConnection: a setting the when names that has nothing stored is read at its declared default', () => {
	// The node relies on its default: mode "apikey" when nothing is stored
	const properties = [{ name: 'auth', path: 'auth', type: 'string', enum: ['apikey', 'none'], default: 'apikey' }] as ServiceProperty[];
	const onlyKeyed = { credentials: { type: 'mysql', when: { auth: ['apikey'] } } as ServiceCredentials, properties };
	assert.equal(takesConnection(onlyKeyed, {}), true);
	assert.equal(takesConnection(onlyKeyed, { auth: 'none' }), false);
	// Declared default "none": nothing stored takes no connection, where the empty setting would
	const offByDefault = { credentials: { type: 'mysql', when: { auth: ['apikey', null] } } as ServiceCredentials, properties: [{ ...properties[0], default: 'none' }] as ServiceProperty[] };
	assert.equal(takesConnection(offByDefault, {}), false);
	// A deprecated declared default is never the default: the first offered choice is
	const deprecatedDefault = { credentials: { type: 'mysql', when: { auth: ['apikey'] } } as ServiceCredentials, properties: [{ name: 'auth', path: 'auth', type: 'string', enum: [['old', 'Old', { deprecated: true }], 'apikey'], default: 'old' }] as unknown as ServiceProperty[] };
	assert.equal(takesConnection(deprecatedDefault, {}), true);
});

test('takesConnection: every setting a when names must hold', () => {
	const both = { credentials: { type: 'mysql', when: { auth: ['apikey'], mode: ['remote'] } } as ServiceCredentials };
	assert.equal(takesConnection(both, { auth: 'apikey', mode: 'remote' }), true);
	assert.equal(takesConnection(both, { auth: 'apikey', mode: 'local' }), false);
});

// =============================================================================
// connectionProblem
// =============================================================================

test('connectionProblem: a node that takes none has none', () => {
	assert.equal(connectionProblem({}, {}, LIST), null);
	assert.equal(connectionProblem(KEYED, { auth: 'none' }, LIST), null);
});

test('connectionProblem: a node naming no connection', () => {
	assert.deepEqual(connectionProblem(MYSQL, {}, LIST), { reason: 'no_connection_name', text: 'This node has no connection yet: pick one in its settings, or add one.' });
	assert.equal(connectionProblem(MYSQL, { connection: '  ' }, LIST)?.reason, 'no_connection_name');
});

test('connectionProblem: a name that finds nothing', () => {
	assert.deepEqual(connectionProblem(MYSQL, { connection: 'orders-test' }, LIST), { reason: 'name_not_found', text: 'No MySQL connection called "orders-test" is available to you.' });
});

test('connectionProblem: a disabled connection, and one signed out, say who can put it right', () => {
	// The person's own: they turn it on themselves
	const disabled = { ...MINE, status: 'disabled' as const };
	assert.deepEqual(connectionProblem(MYSQL, { connection: 'Sales DB' }, [disabled]), { reason: 'connection_disabled', text: 'Sales DB (yours) is turned off.', connection: disabled });
	// Someone else's: an admin of its team, or of the workspace, can
	const signedOut = { ...TEAM_CORP, status: 'auth_required' as const };
	assert.deepEqual(connectionProblem(MYSQL, { connection: 'Corp MySQL' }, [signedOut]), { reason: 'sign_in_needed', text: "Corp MySQL (your team's) needs signing in again. An admin of Development can sign it in again.", connection: signedOut });
	const teamOff = { ...TEAM_CORP, status: 'disabled' as const };
	assert.equal(connectionProblem(MYSQL, { connection: 'Corp MySQL' }, [teamOff])?.text, "Corp MySQL (your team's) is turned off. An admin of Development can turn it on.");
	const orgOff = { ...ORG_SALES, used: true, status: 'disabled' as const };
	assert.equal(connectionProblem(MYSQL, { connection: 'Sales DB' }, [orgOff])?.text, "sales db (the organization's) is turned off. An admin of acme can turn it on.");
	// A team connection the person may change (an admin of that team): no one else to name
	assert.equal(connectionProblem(MYSQL, { connection: 'Corp MySQL' }, [{ ...teamOff, canEdit: true }])?.text, "Corp MySQL (your team's) is turned off.");
});

test('connectionProblem: a name that finds an active connection has none', () => {
	assert.equal(connectionProblem(MYSQL, { connection: 'sales db' }, LIST), null);
});

// =============================================================================
// connectionProblem: what the connection allows
// =============================================================================

/** A model node: one scoped choice setting with a declared default. */
const CHAT: ServiceWithCredentials = {
	credentials: { type: 'anthropic', label: 'Anthropic', scopes: [{ field: 'model' }] } as ServiceCredentials,
	properties: [{ name: 'model', type: 'string', title: 'Model', path: 'model', default: 'sonnet', enum: [['sonnet', 'Sonnet'], ['haiku', 'Haiku'], ['opus', 'Opus']] } as ServiceProperty],
};

/** A database node: one scoped text setting with no default, under a group. */
const DB: ServiceWithCredentials = {
	credentials: { type: 'mysql', label: 'MySQL', scopes: [{ field: 'database' }] } as ServiceCredentials,
	properties: [{ name: 'target', title: 'Target', properties: [{ name: 'database', type: 'string', title: 'Database', path: 'target.database' }] } as unknown as ServiceProperty],
};

/** The person's Claude, allowing one model. */
const CLAUDE = connection({ id: 'a1', name: 'Claude', type: 'anthropic', scopes: { model: ['haiku'] } });

test('connectionProblem: a stored value the connection does not allow is not_allowed, in the server words', () => {
	assert.deepEqual(connectionProblem(CHAT, { connection: 'Claude', model: 'opus' }, [CLAUDE]), { reason: 'not_allowed', text: 'Claude (yours) does not allow model opus.', connection: CLAUDE });
	assert.equal(connectionProblem(CHAT, { connection: 'Claude', model: 'haiku' }, [CLAUDE]), null);
	assert.equal(connectionProblem(CHAT, { connection: 'Claude', model: 'opus' }, [{ ...CLAUDE, scopes: { model: '*' } }]), null);
	// A setting absent from the connection's map allows nothing
	assert.equal(connectionProblem(CHAT, { connection: 'Claude', model: 'haiku' }, [{ ...CLAUDE, scopes: {} }])?.reason, 'not_allowed');
});

test('connectionProblem: nothing stored is not judged as the declared default; the node checks the value it uses', () => {
	// The declared default sonnet is not allowed, but nothing is stored: no problem
	assert.equal(connectionProblem(CHAT, { connection: 'Claude' }, [CLAUDE]), null);
	assert.equal(connectionProblem(CHAT, { connection: 'Claude' }, [{ ...CLAUDE, scopes: { model: ['haiku', 'opus'] } }]), null);
	// A connection that allows no model refuses still
	assert.equal(connectionProblem(CHAT, { connection: 'Claude' }, [{ ...CLAUDE, scopes: { model: [] } }])?.text, 'Claude (yours) does not allow any model.');
});

test('connectionProblem: nothing stored and no default fails only when the connection allows nothing', () => {
	const sales = connection({ id: 'd1', name: 'Sales DB', scopes: { database: ['sales'] } });
	assert.equal(connectionProblem(DB, { connection: 'Sales DB' }, [sales]), null);
	// Several, or everything: the value may still arrive with a call, where the node checks it
	assert.equal(connectionProblem(DB, { connection: 'Sales DB' }, [{ ...sales, scopes: { database: ['sales', 'hr'] } }]), null);
	assert.equal(connectionProblem(DB, { connection: 'Sales DB' }, [{ ...sales, scopes: { database: ['*'] } }]), null);
	assert.equal(connectionProblem(DB, { connection: 'Sales DB' }, [{ ...sales, scopes: { database: [] } }])?.text, 'Sales DB (yours) does not allow any database.');
	// The value is read at the setting's own path, and a pattern admits it
	assert.equal(connectionProblem(DB, { connection: 'Sales DB', target: { database: 'logs-1' } }, [{ ...sales, scopes: { database: ['logs-*'] } }]), null);
});

test('connectionProblem: a selector branch that takes a typed value is judged by what is typed, as the server resolves it', () => {
	const typed: ServiceWithCredentials = {
		credentials: CHAT!.credentials,
		properties: [{ name: 'model', type: 'string', title: 'Model', path: 'model', enum: { haiku: { title: 'Haiku', properties: [] }, custom: { title: 'Custom', properties: [{ name: 'customModel', type: 'string', required: true, path: 'customModel' }] } } } as unknown as ServiceProperty],
	};
	// A typed id the connection lists, or a pattern admits, is allowed
	assert.equal(connectionProblem(typed, { connection: 'Claude', model: 'custom', customModel: 'haiku' }, [CLAUDE]), null);
	assert.equal(connectionProblem(typed, { connection: 'Claude', model: 'custom', customModel: 'claude-x' }, [{ ...CLAUDE, scopes: { model: ['claude-*'] } }]), null);
	// One it does not is named as typed
	assert.equal(connectionProblem(typed, { connection: 'Claude', model: 'custom', customModel: 'gpt-9' }, [CLAUDE])?.text, 'Claude (yours) does not allow model gpt-9.');
});

test('connectionProblem: a pattern matches across "/" only where the service does not declare the setting one path segment', () => {
	const chatText: ServiceWithCredentials = { credentials: { type: 'anthropic', scopes: [{ field: 'model' }] } as ServiceCredentials, properties: [{ name: 'model', type: 'string', path: 'model' } as ServiceProperty] };
	const family = { ...CLAUDE, scopes: { model: ['meta-llama/*'] } };
	assert.equal(connectionProblem(chatText, { connection: 'Claude', model: 'meta-llama/llama-3' }, [family]), null);
	const segment: ServiceWithCredentials = { ...chatText, credentials: { type: 'anthropic', scopes: [{ field: 'model', segment: true }] } as unknown as ServiceCredentials };
	assert.equal(connectionProblem(segment, { connection: 'Claude', model: 'meta-llama/llama-3' }, [family])?.reason, 'not_allowed');
});

test('connectionProblem: without the node’s schema a value at the root is judged, and nothing stored fails only when the connection allows nothing', () => {
	const summary: ServiceWithCredentials = { credentials: CHAT!.credentials };
	assert.equal(connectionProblem(summary, { connection: 'Claude', model: 'opus' }, [CLAUDE])?.reason, 'not_allowed');
	assert.equal(connectionProblem(summary, { connection: 'Claude' }, [CLAUDE]), null);
	assert.equal(connectionProblem(summary, { connection: 'Claude' }, [{ ...CLAUDE, scopes: {} }])?.text, 'Claude (yours) does not allow any model.');
});

test('allowedValuesOf: the form’s allowed values, by the setting’s path, from the connection the name finds (new)', () => {
	assert.deepEqual(allowedValuesOf(DB, connection({ id: 'd1', name: 'Sales DB', scopes: { database: ['sales'] } })), { 'target.database': { entry: ['sales'], connection: 'Sales DB', segment: false } });
	assert.deepEqual(allowedValuesOf(CHAT, { ...CLAUDE, scopes: {} }), { model: { entry: undefined, connection: 'Claude', segment: false } });
	assert.equal(allowedValuesOf(CHAT, undefined), undefined);
	assert.equal(allowedValuesOf(MYSQL, MINE), undefined);
});

// =============================================================================
// initialConnection
// =============================================================================

test('initialConnection: the standard name when a connection of it is available', () => {
	assert.equal(initialConnection(MYSQL_TYPE, LIST), 'Sales DB');
});

test('initialConnection: else the name of the only connection of the type', () => {
	assert.equal(initialConnection({ ...MYSQL_TYPE, standardName: 'MySQL' }, [ORG_SALES, TEAM_CORP]), 'Corp MySQL');
});

test('initialConnection: else none', () => {
	assert.equal(initialConnection({ ...MYSQL_TYPE, standardName: 'MySQL' }, LIST), undefined);
	assert.equal(initialConnection({ ...MYSQL_TYPE, standardName: 'MySQL' }, []), undefined);
	assert.equal(initialConnection(undefined, LIST), undefined);
});

// =============================================================================
// A CONNECTION BY NAME AND TYPE
// =============================================================================

test('connectionWithType: the name then its type; a name that is the type label, once, then "connection"', () => {
	assert.deepEqual(connectionWithType('Sales DB', 'MySQL'), { name: 'Sales DB', after: ' · MySQL' });
	assert.deepEqual(connectionWithType('Mistral AI', 'Mistral AI'), { name: 'Mistral AI', after: ' connection' });
	assert.deepEqual(connectionWithType('mistral  ai ', 'Mistral AI'), { name: 'mistral  ai ', after: ' connection' }, 'compared as the keyring compares names');
});

// =============================================================================
// CREDENTIAL MODES
// =============================================================================

/** Google connections in each mode: the person's own Gemini key, their own sign-in, the team's service account. */
const GEMINI_KEY = connection({ id: 'g1', name: 'Gemini', type: 'google', fields: { credentialMode: 'apiKey' } });
const MY_GOOGLE = connection({ id: 'g2', name: 'Google', type: 'google', fields: { credentialMode: 'user' } });
const TEAM_ROBOT = connection({ id: 'g3', name: 'Robot', type: 'google', level: { kind: 'team', teamId: 'dev' }, ownerName: 'Development', canEdit: false, fields: { credentialMode: 'serviceAccount' } });
const GOOGLE_LIST = [MY_GOOGLE, TEAM_ROBOT, GEMINI_KEY];

/** Gemini's node: Google connections in the API key mode alone. */
const GEMINI = { credentials: { type: 'google', label: 'Google', credentialModes: ['apiKey'] } as ServiceCredentials };

/** Google's type, with its standard name. */
const GOOGLE_TYPE: IConnectionType = { type: 'google', label: 'Google', standardName: 'Google', fields: [] };

test('a node that takes some credential modes lists, and its name finds, only connections in them; one that lists none takes every one', () => {
	assert.deepEqual(availableOfType(GOOGLE_LIST, 'google', ['apiKey']).map(({ id }) => id), ['g1']);
	assert.deepEqual(availableOfType(GOOGLE_LIST, 'google', ['user', 'serviceAccount']).map(({ id }) => id), ['g2', 'g3']);
	assert.deepEqual(availableOfType(GOOGLE_LIST, 'google').map(({ id }) => id), ['g1', 'g2', 'g3']);
	assert.deepEqual(availableOfType(GOOGLE_LIST, 'google', []).map(({ id }) => id), ['g1', 'g2', 'g3']);
	// A connection that states no mode is in none of them
	assert.deepEqual(availableOfType([connection({ id: 'x', name: 'Old', type: 'google' })], 'google', ['apiKey']), []);

	assert.equal(findConnection(GOOGLE_LIST, 'google', 'gemini', ['apiKey']), GEMINI_KEY);
	assert.equal(findConnection(GOOGLE_LIST, 'google', 'Google', ['apiKey']), undefined);
	assert.equal(findConnection(GOOGLE_LIST, 'google', 'Google'), MY_GOOGLE);
	assert.equal(inCredentialModes(MY_GOOGLE, ['user']), true);
	assert.equal(inCredentialModes(MY_GOOGLE, ['apiKey']), false);
});

test("a name that finds a connection in a mode the node does not take refuses it in the server's code and words, never another level's", () => {
	const problem = connectionProblem(GEMINI, { connection: 'Google' }, GOOGLE_LIST);
	assert.deepEqual(problem, { reason: 'connection_mismatch', text: 'Google (yours) is not in a credential mode this node takes (apiKey).', connection: MY_GOOGLE });
	assert.deepEqual(modeProblem(TEAM_ROBOT, ['apiKey', 'user'])?.text, "Robot (your team's) is not in a credential mode this node takes (apiKey or user).");
	// One in a mode the node takes, or a node that takes every mode: nothing wrong
	assert.equal(connectionProblem(GEMINI, { connection: 'Gemini' }, GOOGLE_LIST), null);
	assert.equal(connectionProblem({ credentials: { type: 'google' } as ServiceCredentials }, { connection: 'Google' }, GOOGLE_LIST), null);
	assert.equal(modeProblem(MY_GOOGLE, undefined), null);
});

test('a dropped node starts only on a connection in a mode it takes', () => {
	// The standard name finds a sign-in: not Gemini's; its only API key connection is
	assert.equal(initialConnection(GOOGLE_TYPE, GOOGLE_LIST, ['apiKey']), 'Gemini');
	assert.equal(initialConnection(GOOGLE_TYPE, GOOGLE_LIST, ['user']), 'Google');
	// None in its modes: none
	assert.equal(initialConnection(GOOGLE_TYPE, [MY_GOOGLE, TEAM_ROBOT], ['apiKey']), undefined);
	// Every mode: the standard name, as before
	assert.equal(initialConnection(GOOGLE_TYPE, GOOGLE_LIST), 'Google');
});

test('a dropped node of one credential mode starts on the connection named by the standard name and that mode title', () => {
	const google: IConnectionType = { type: 'google', label: 'Google', standardName: 'Google', fields: [{ name: 'credentialMode', path: 'credentialMode', type: 'string', default: 'user', enum: { user: { title: 'Sign in as a user', properties: [] }, apiKey: { title: 'API key', properties: [] } } } as ServiceProperty] };
	const named = connection({ id: 'g4', name: 'Google API key', type: 'google', fields: { credentialMode: 'apiKey' } });
	// Two connections in the API key mode: the one under the derived name, not the only-one rule
	assert.equal(initialConnection(google, [MY_GOOGLE, GEMINI_KEY, named], ['apiKey']), 'Google API key');
	// The sign-in under the bare standard name is not taken for the API key mode
	assert.equal(initialConnection(google, [MY_GOOGLE], ['apiKey']), undefined);
});
