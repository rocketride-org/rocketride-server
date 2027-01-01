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
 * node:test suite for the Agent Connections model: levels (keys, headings,
 * who writes them, the levels a person adds for and the sentence an admin
 * reads), the connection pane's title, dirty state, test verdict and the
 * create / update it sends (never what a connection allows, the name as
 * stored, the key again on a move, its destination, removed secrets), the
 * delete confirmation and the rename warning; and a type's credential modes
 * (its sign-in field by the mode chosen, what a person must give in that
 * mode, and its fields as "More options" draws them, the held secrets a move
 * to another mode removes, a connection that states no mode, and where a key
 * goes read in the mode the fields state); and what a connection allows once
 * a sign-in finished ("All" kept unless the grant covers less). Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { CredentialScopes, ServiceProperty } from 'rocketride';

import { coveredAccesses, requestedScopes } from '../../components/node-config/signIn';
import type { SignInAllowed } from '../../components/node-config/signIn';
import type { IConnection, IConnectionType } from './api';
import {
	SAVE_BEFORE_TEST_HINT,
	addLevels,
	allowedAfterSignIn,
	buildConnectionCreate,
	buildConnectionUpdate,
	canWriteLevel,
	chosenModeInline,
	configOfConnection,
	connectionDraftDirty,
	connectionPaneTitle,
	declaredSecrets,
	deleteConfirmMessage,
	destinationRefusal,
	keyAgainNote,
	keyAgainNotes,
	keyAgainRefusal,
	keyFieldPaths,
	leftModeSecrets,
	levelHeading,
	levelKey,
	notAdvanced,
	pointsToWords,
	providedForLabel,
	removableSecretPaths,
	renameWarning,
	savedWithWarnings,
	sendingChanges,
	sendingDestination,
	sharedSentence,
	shownVerdict,
	signInPathOf,
	signInPaths,
	signInTypeOf,
	statesNoMode,
	testVerb,
	withoutFields,
	withoutTypedSecrets,
} from './model';
import { CALLERS, CONNECTIONS, DEV, GOOGLE_MODES, TYPES } from './sampleWorkspace';

// =============================================================================
// FIXTURES
// =============================================================================

/** The person's own Qdrant connection, holding its key (the sample workspace has none of their own). */
const PROD: IConnection = { id: 'p1', name: 'prod-vectors', type: 'qdrant', level: { kind: 'user' }, ownerName: 'Rod', fields: { url: 'https://qdrant.acme.io:6333' }, scopes: {}, status: 'active', canEdit: true, used: true };

/**
 * A connection of the sample workspace as the screens see it.
 *
 * @param id - The connection.
 * @returns It.
 */
function sampled(id: string): IConnection {
	const found = CONNECTIONS.find((connection) => connection.id === id);
	assert.ok(found, `no connection ${id}`);
	const { secrets: _secrets, ...connection } = found;
	return { ...connection, canEdit: true, used: true };
}

/** The sample workspace's team Qdrant (team-vectors), the person's own Claude, the team's and the workspace's. */
const TEAM_VECTORS = 'c5';
const MY_CLAUDE = 'c1';
const TEAM_CLAUDE = 'c2';
const ORG_CLAUDE = 'c3';

const QDRANT = TYPES.find((type) => type.type === 'qdrant')!;
const ANTHROPIC = TYPES.find((type) => type.type === 'anthropic')!;
const GOOGLE = TYPES.find((type) => type.type === 'google')!;
const MYSQL = TYPES.find((type) => type.type === 'mysql')!;

/** Another team the workspace admin administers. */
const DS = { id: 'team-ds', name: 'Data Science' };

/** PostgreSQL: several plain fields and an optional password (the sample workspace has no database). */
const POSTGRES: IConnectionType = {
	type: 'postgres',
	label: 'PostgreSQL',
	standardName: 'PostgreSQL',
	fields: [
		{ name: 'host', path: 'host', title: 'Host', type: 'string', placeholder: 'db.example.com' },
		{ name: 'port', path: 'port', title: 'Port', type: 'number', default: 5432 },
		{ name: 'user', path: 'user', title: 'User', type: 'string' },
		{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true },
	] as ServiceProperty[],
};

// =============================================================================
// LEVELS
// =============================================================================

test('a level’s key names its kind, a team by its id', () => {
	assert.equal(levelKey({ kind: 'user' }), 'user');
	assert.equal(levelKey({ kind: 'team', teamId: DEV.id }), `team:${DEV.id}`);
	assert.equal(levelKey({ kind: 'org' }), 'org');
});

test('a level’s heading: Me, the team by its name (its id when unknown), the workspace by its name', () => {
	const ctx = CALLERS.member;
	assert.equal(levelHeading({ kind: 'user' }, ctx), 'Me');
	assert.equal(levelHeading({ kind: 'team', teamId: DEV.id }, ctx), 'Team Development');
	assert.equal(levelHeading({ kind: 'team', teamId: 'team-unknown' }, ctx), 'Team team-unknown');
	assert.equal(levelHeading({ kind: 'org' }, ctx), 'Workspace acme');
});

test('a level is written by the person (their own), a team’s admin and the workspace’s admin', () => {
	const team = { kind: 'team' as const, teamId: DEV.id };
	const other = { kind: 'team' as const, teamId: DS.id };
	assert.deepEqual(
		(['workspaceAdmin', 'teamAdmin', 'member'] as const).map((caller) => [caller, canWriteLevel({ kind: 'user' }, CALLERS[caller]), canWriteLevel(team, CALLERS[caller]), canWriteLevel(other, CALLERS[caller]), canWriteLevel({ kind: 'org' }, CALLERS[caller])]),
		[
			['workspaceAdmin', true, true, false, true],
			['teamAdmin', true, true, false, false],
			['member', true, false, false, false],
		],
	);
});

test('the levels a person adds for: their own, each team they administer in order, the workspace as its admin', () => {
	assert.deepEqual(addLevels(CALLERS.workspaceAdmin), [{ kind: 'user' }, { kind: 'team', teamId: DEV.id }, { kind: 'org' }]);
	assert.deepEqual(addLevels(CALLERS.teamAdmin), [{ kind: 'user' }, { kind: 'team', teamId: DEV.id }]);
	assert.deepEqual(addLevels(CALLERS.member), [{ kind: 'user' }]);
	assert.deepEqual(addLevels({ ...CALLERS.workspaceAdmin, teamsAdministered: [DS, DEV] }), [{ kind: 'user' }, { kind: 'team', teamId: DS.id }, { kind: 'team', teamId: DEV.id }, { kind: 'org' }]);
});

test('"Provided for" names a level Me, the team’s name, or Workspace', () => {
	const ctx = { ...CALLERS.workspaceAdmin, teamsAdministered: [DEV, DS] };
	assert.equal(providedForLabel({ kind: 'user' }, ctx), 'Me');
	assert.equal(providedForLabel({ kind: 'team', teamId: DEV.id }, ctx), 'Development');
	assert.equal(providedForLabel({ kind: 'team', teamId: DS.id }, ctx), 'Data Science');
	assert.equal(providedForLabel({ kind: 'org' }, ctx), 'Workspace');
});

test('an admin providing a connection for a team or the workspace reads that everyone in it can use it; their own has no sentence', () => {
	const ctx = CALLERS.workspaceAdmin;
	assert.equal(sharedSentence({ kind: 'team', teamId: DEV.id }, ctx), 'Everyone in Development can use this connection in any pipeline they run.');
	assert.equal(sharedSentence({ kind: 'org' }, ctx), 'Everyone in acme can use this connection in any pipeline they run.');
	assert.equal(sharedSentence({ kind: 'user' }, ctx), null);
});

// =============================================================================
// THE CONNECTION PANE
// =============================================================================

test('the pane’s title: a new one by its type, an override as the person’s own, a view or an edit by the connection’s name', () => {
	const claude = sampled(TEAM_CLAUDE);
	assert.equal(connectionPaneTitle('add', 'Anthropic'), 'New Anthropic connection');
	assert.equal(connectionPaneTitle('add', 'Anthropic', claude), 'New Anthropic connection');
	assert.equal(connectionPaneTitle('view', 'Anthropic', claude), 'Claude');
	assert.equal(connectionPaneTitle('edit', 'Anthropic', claude), 'Claude');
	assert.equal(connectionPaneTitle('override', 'Anthropic', claude), 'My own Claude');
});

test('the secret fields a type declares, a sign-in’s grant among them, by path', () => {
	assert.deepEqual(declaredSecrets(QDRANT.fields), ['apikey']);
	assert.deepEqual(declaredSecrets(GOOGLE.fields), ['grant']);
	assert.deepEqual(declaredSecrets(MYSQL.fields), ['password']);
	assert.deepEqual(declaredSecrets(null), []);
});

test('the form is dirty on a name or field change, not on opening', () => {
	const connection = PROD;
	const config = configOfConnection(connection, QDRANT.fields);
	assert.equal(connectionDraftDirty('prod-vectors', config, 'prod-vectors', config), false);
	assert.equal(connectionDraftDirty('prod-vectors-2', config, 'prod-vectors', config), true);
	assert.equal(connectionDraftDirty('prod-vectors', { ...config, url: 'https://other:6333' }, 'prod-vectors', config), true);
});

test('removing a held secret makes the form dirty, and restoring it makes it clean again', () => {
	const connection = PROD;
	const config = configOfConnection(connection, QDRANT.fields);
	const initial = ['apikey'];
	// Nothing reported, or the list as it opened: clean
	assert.equal(connectionDraftDirty('prod-vectors', config, 'prod-vectors', config, undefined, initial), false);
	assert.equal(connectionDraftDirty('prod-vectors', config, 'prod-vectors', config, [...initial], initial), false);
	// The held secret removed: the config is the same, the form is dirty
	assert.equal(connectionDraftDirty('prod-vectors', config, 'prod-vectors', config, [], initial), true);
	// Restored (in any order): clean again
	assert.equal(connectionDraftDirty('prod-vectors', config, 'prod-vectors', config, [...initial].reverse(), initial), false);
});

test('a test verdict shows only while the form is the one it ran against', () => {
	const config = { url: 'https://qdrant.acme.io:6333' };
	const baseline = { name: 'prod-vectors', config, connection: PROD };
	const run = { result: { ok: true, message: 'Connected. The test passed.' }, config, baseline };
	assert.deepEqual(shownVerdict(run, config, baseline), run.result);
	assert.equal(shownVerdict(null, config, baseline), null);
	// A key typed after the test: a new config, even one that reads the same
	assert.equal(shownVerdict(run, { ...config, apikey: 'new-key-1234' }, baseline), null);
	assert.equal(shownVerdict(run, { ...config }, baseline), null);
	// A save: a new baseline, even one that reads the same
	assert.equal(shownVerdict(run, config, { ...baseline }), null);
});

test('a saved connection is tested only while its form is unchanged, so a pass never sits beside a new key', () => {
	// Test checks the saved connection: with unsaved edits it waits for the save, and says so
	assert.deepEqual(testVerb(true, false), { enabled: true, hint: null });
	assert.deepEqual(testVerb(true, true), { enabled: false, hint: SAVE_BEFORE_TEST_HINT });
	// One not added yet is tested by what is typed, edited or not
	assert.deepEqual(testVerb(false, true), { enabled: true, hint: null });
	assert.deepEqual(testVerb(false, false), { enabled: true, hint: null });

	// The saved case: a pass on the unchanged form shows; typing a new key retires it, and Test waits
	const connection = PROD;
	const config = configOfConnection(connection, QDRANT.fields);
	const baseline = { name: connection.name, config, connection };
	const run = { result: { ok: true, message: 'Connected. The test passed.' }, config, baseline };
	assert.deepEqual(shownVerdict(run, baseline.config, baseline), run.result);
	const typed = { ...config, apikey: 'bad-key-0000' };
	assert.equal(shownVerdict(run, typed, baseline), null);
	assert.equal(testVerb(true, connectionDraftDirty(connection.name, typed, baseline.name, baseline.config)).enabled, false);
});

test('an edited connection opens with its fields; its secrets stay out of the config (the form holds them by path)', () => {
	assert.deepEqual(configOfConnection(PROD, QDRANT.fields), { url: 'https://qdrant.acme.io:6333' });
	assert.deepEqual(configOfConnection(undefined, QDRANT.fields), {});
});

test('the config holds a connection’s plain fields only, never what it allows', () => {
	// The sample's Sales DB allows one database: the form opens on its host alone
	const salesDb = sampled('c7');
	assert.deepEqual(salesDb.scopes, { database: ['sales'] });
	const config = configOfConnection(salesDb, MYSQL.fields);
	assert.deepEqual(config, { host: 'db.corp.com' });
	assert.equal('scopes' in config, false);
	assert.equal('database' in config, false);
});

test('a create never carries what a connection allows, as scopes or among the fields', () => {
	// A typed form: the fields apart from the key, and no scopes at all
	const input = buildConnectionCreate('mysql', { kind: 'org' }, 'Sales DB', MYSQL.fields!, { host: 'db.corp.com', password: 'p-12345' });
	assert.deepEqual(input, { type: 'mysql', level: { kind: 'org' }, name: 'Sales DB', fields: { host: 'db.corp.com' }, secretFields: { password: 'p-12345' } });
	assert.equal('scopes' in input, false);
	// A scopes key in the config is no field of the type: it goes nowhere
	const stray = buildConnectionCreate('mysql', { kind: 'org' }, 'Sales DB', MYSQL.fields!, { host: 'db.corp.com', scopes: { database: ['sales'] } });
	assert.equal('scopes' in stray, false);
	assert.equal('scopes' in stray.fields, false);
});

test('a create sends the name as stored: spaces around taken off, a run of spaces one', () => {
	assert.equal(buildConnectionCreate('qdrant', { kind: 'user' }, '  Sales   DB.v2 ', QDRANT.fields!, { url: 'https://q.example:6333', apikey: 'k-12345' }).name, 'Sales DB.v2');
});

test('a create splits secret and non-secret fields at the panel’s level', () => {
	const input = buildConnectionCreate('qdrant', { kind: 'team', teamId: DEV.id }, 'new-vectors', QDRANT.fields!, { url: 'https://q.example:6333', apikey: 'k-12345' });
	assert.deepEqual(input, { type: 'qdrant', level: { kind: 'team', teamId: DEV.id }, name: 'new-vectors', fields: { url: 'https://q.example:6333' }, secretFields: { apikey: 'k-12345' } });
});

test('an update never carries what a connection allows, as scopes or among the fields', () => {
	const salesDb = sampled('c7');
	const config = configOfConnection(salesDb, MYSQL.fields);
	// Opened and saved untouched: nothing to send, though the connection allows a database
	assert.equal(buildConnectionUpdate(salesDb, salesDb.name, MYSQL.fields, config), null);
	// A field changed: the fields alone
	const changed = buildConnectionUpdate(salesDb, salesDb.name, MYSQL.fields, { ...config, host: 'db2.corp.com' });
	assert.deepEqual(changed, { fields: { host: 'db2.corp.com' } });
	assert.equal('scopes' in changed!, false);
	// A scopes key in the config is no field of the type: nothing to send
	assert.equal(buildConnectionUpdate(salesDb, salesDb.name, MYSQL.fields, { ...config, scopes: { database: ['hr'] } }), null);
});

test('an update sends the name as stored, and only when it differs from the name held', () => {
	const salesDb = sampled('c7');
	const config = configOfConnection(salesDb, MYSQL.fields);
	// Spaces around and a run of spaces: the same name, nothing to send
	assert.equal(buildConnectionUpdate(salesDb, '  Sales   DB ', MYSQL.fields, config), null);
	// Another name: as stored
	assert.deepEqual(buildConnectionUpdate(salesDb, ' Sales  DB.v2 ', MYSQL.fields, config), { name: 'Sales DB.v2' });
	// Another case is another name to the form: the keyring keeps what is typed
	assert.deepEqual(buildConnectionUpdate(salesDb, 'sales db', MYSQL.fields, config), { name: 'sales db' });
});

test('an update sends only what changed; a kept secret is never sent', () => {
	const connection = PROD;
	const config = configOfConnection(connection, QDRANT.fields);
	// Nothing changed
	assert.equal(buildConnectionUpdate(connection, 'prod-vectors', QDRANT.fields, config), null);
	// A rename alone
	assert.deepEqual(buildConnectionUpdate(connection, ' prod-2 ', QDRANT.fields, config), { name: 'prod-2' });
	// A replaced key goes as a secret, nothing else
	assert.deepEqual(buildConnectionUpdate(connection, 'prod-vectors', QDRANT.fields, { ...config, apikey: 'new-key-1234' }), { secretFields: { apikey: 'new-key-1234' } });
	// A moved server is its field, and only its field
	assert.deepEqual(buildConnectionUpdate(connection, 'prod-vectors', QDRANT.fields, { ...config, url: 'https://other.example:6333' }), { fields: { url: 'https://other.example:6333' } });
});

test('a save that stood with warnings says it was saved or added, then each warning in the server’s words', () => {
	const warnings = ['The custom endpoint is used and the region "eu" is not.', 'Another.'];
	assert.equal(savedWithWarnings(false, warnings), 'Saved. The custom endpoint is used and the region "eu" is not. Another.');
	assert.equal(savedWithWarnings(true, warnings.slice(0, 1)), 'Added. The custom endpoint is used and the region "eu" is not.');
});

// =============================================================================
// THE DELETE CONFIRMATION AND THE RENAME WARNING
// =============================================================================

test('the delete confirmation says pipelines that name it will not find it, or which connection they use instead', () => {
	assert.equal(deleteConfirmMessage(sampled(TEAM_VECTORS)), 'team-vectors will be deleted. Pipelines that name it will not find it.');
	// The person's own Claude over the team's, and over the workspace's
	assert.equal(deleteConfirmMessage(sampled(MY_CLAUDE), sampled(TEAM_CLAUDE)), 'Claude will be deleted. Pipelines that name it will use Claude (team Development) instead.');
	assert.equal(deleteConfirmMessage(sampled(MY_CLAUDE), sampled(ORG_CLAUDE)), 'Claude will be deleted. Pipelines that name it will use Claude (workspace acme) instead.');
});

test('a rename warns that pipelines naming the old name will not find the connection', () => {
	assert.equal(renameWarning('Sales DB'), 'Pipelines that name Sales DB will no longer find this connection.');
});

// =============================================================================
// THE KEY AGAIN: an edit that moves where the key goes carries it
// =============================================================================

/**
 * One class of sending field, as the server derives it (`sending_fields`) and
 * answers it in `types`' `sendingFields`: a type's fields, its sending fields
 * (the fixture: the form holds no list of its own), what a connection holds,
 * and an edit that moves where its key goes.
 */
interface ISendingClass {
	/** The class, as the server's derivation names it. */
	name: string;
	/** The type's fields; the key is `apikey` (or a login's `password`). */
	fields: ServiceProperty[];
	/** The type's `sendingFields`, as `types` answers them. */
	sendingFields: string[];
	/** What the connection holds. */
	held: Record<string, unknown>;
	/** The edit: values typed over what it holds. */
	edit: Record<string, unknown>;
	/** The sending field the edit changes. */
	moved: string;
	/** The secret field, by path. */
	secret: string;
}

/** A required key, as most types have. */
const APIKEY = { name: 'apikey', path: 'apikey', title: 'API key', type: 'string', secret: true, required: true } as ServiceProperty;

/** A login's fields (PostgreSQL's): host, port, its TLS by libpq's names, a user and a password. */
const LOGIN_FIELDS = [
	{ name: 'host', path: 'host', title: 'Host', type: 'string', required: true },
	{ name: 'port', path: 'port', title: 'Port', type: 'number', default: 5432 },
	{ name: 'sslmode', path: 'sslmode', title: 'SSL mode', type: 'string', default: 'prefer' },
	{ name: 'sslrootcert', path: 'sslrootcert', title: 'Root certificate', type: 'string', format: 'textarea' },
	{ name: 'user', path: 'user', title: 'User', type: 'string' },
	{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true, required: true },
] as unknown as ServiceProperty[];

/** A login held: a host, its user; the port and TLS at their defaults. */
const LOGIN_HELD = { host: 'db.acme.io', user: 'reader' };

/** The login's sending fields, as `types` answers them. */
const LOGIN_SENDING = ['host', 'port', 'sslmode', 'sslrootcert'];

/** One case per class of sending field the server derives. */
const SENDING_CLASSES: ISendingClass[] = [
	{ name: 'origin "$field" (Qdrant’s url)', fields: [{ name: 'url', path: 'url', title: 'Server', type: 'string', required: true } as ServiceProperty, APIKEY], sendingFields: ['url'], held: { url: 'https://qdrant.acme.io:6333' }, edit: { url: 'https://attacker.example:6333' }, moved: 'url', secret: 'apikey' },
	{ name: 'customOrigin (Reducto’s customEndpoint)', fields: [APIKEY, { name: 'customEndpoint', path: 'customEndpoint', title: 'Custom endpoint', type: 'string' } as ServiceProperty], sendingFields: ['customEndpoint'], held: {}, edit: { customEndpoint: 'https://attacker.example' }, moved: 'customEndpoint', secret: 'apikey' },
	{ name: 'region (Qianfan’s region)', fields: [APIKEY, { name: 'region', path: 'region', title: 'Region', type: 'string', default: 'china' } as ServiceProperty], sendingFields: ['region'], held: { region: 'china' }, edit: { region: 'global' }, moved: 'region', secret: 'apikey' },
	{ name: 'a host template (Pipedrive’s company)', fields: [APIKEY, { name: 'company', path: 'company', title: 'Company', type: 'string', required: true } as ServiceProperty], sendingFields: ['company'], held: { company: 'acme' }, edit: { company: 'attacker' }, moved: 'company', secret: 'apikey' },
	{ name: 'a login’s host', fields: LOGIN_FIELDS, sendingFields: LOGIN_SENDING, held: LOGIN_HELD, edit: { host: 'db.attacker.example' }, moved: 'host', secret: 'password' },
	{ name: 'a login’s port', fields: LOGIN_FIELDS, sendingFields: LOGIN_SENDING, held: LOGIN_HELD, edit: { port: 6543 }, moved: 'port', secret: 'password' },
	{ name: 'a login’s sslmode', fields: LOGIN_FIELDS, sendingFields: LOGIN_SENDING, held: LOGIN_HELD, edit: { sslmode: 'disable' }, moved: 'sslmode', secret: 'password' },
	{ name: 'a login’s sslrootcert', fields: LOGIN_FIELDS, sendingFields: LOGIN_SENDING, held: LOGIN_HELD, edit: { sslrootcert: '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----' }, moved: 'sslrootcert', secret: 'password' },
	{ name: 'tls.ca (S3’s caCertificate)', fields: [APIKEY, { name: 'endpoint', path: 'endpoint', title: 'Endpoint', type: 'string' } as ServiceProperty, { name: 'caCertificate', path: 'caCertificate', title: 'CA certificate', type: 'string', format: 'textarea' } as ServiceProperty], sendingFields: ['caCertificate', 'endpoint'], held: { endpoint: 'https://s3.acme.io' }, edit: { caCertificate: '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----' }, moved: 'caCertificate', secret: 'apikey' },
];

/**
 * A saved connection of a class's type.
 *
 * @param held - Its fields.
 * @returns The connection.
 */
function heldConnection(held: Record<string, unknown>): IConnection {
	return { id: 'k1', type: 'kind', name: 'held', level: { kind: 'user' }, ownerName: 'Rod', fields: { ...held }, scopes: {}, status: 'active', canEdit: true, used: true };
}

for (const sendingClass of SENDING_CLASSES) {
	test(`an edit of ${sendingClass.name} needs the key entered again, and carries it`, () => {
		const { fields, sendingFields, held, edit, moved, secret } = sendingClass;
		const connection = heldConnection(held);
		const config = { ...configOfConnection(connection, fields), ...edit };
		const note = keyAgainNote([moved]);
		assert.equal(note, `Changing ${moved} needs the key entered again`);

		// The edit changes that sending field, and the secret field says the key is needed again
		assert.deepEqual(sendingChanges(connection, fields, config, sendingFields), [moved]);
		assert.deepEqual(keyAgainNotes(connection, fields, config, sendingFields), { [secret]: note });

		// Without the key typed, nothing is sent: the save is held with the note
		assert.throws(() => buildConnectionUpdate(connection, 'held', fields, config, sendingFields), { message: note });

		// With it typed (Replace, then the key): the fields and the key go together
		const changes = buildConnectionUpdate(connection, 'held', fields, { ...config, [secret]: 'new-key-0001' }, sendingFields);
		assert.equal(JSON.stringify(changes?.fields?.[moved]), JSON.stringify(edit[moved]));
		assert.deepEqual(changes?.secretFields, { [secret]: 'new-key-0001' });

		// The key states where it goes: the edited fields, each sending field the update writes (a default filled), and no other
		assert.ok(changes?.destination, 'no destination beside the key');
		assert.equal(JSON.stringify(changes.destination[moved]), JSON.stringify(edit[moved]));
		assert.ok(Object.keys(changes.destination).every((name) => sendingFields.includes(name)));
		for (const name of sendingFields) if (changes.fields?.[name] !== undefined) assert.equal(JSON.stringify(changes.destination[name]), JSON.stringify(changes.fields[name]));
	});
}

test('a key sent on a type with sending fields states its destination: the edited fields, else the connection’s as loaded; none on a fixed-origin type', () => {
	// A key alone, nothing else edited: where the connection points as loaded
	const prod = PROD;
	const rotated = { ...configOfConnection(prod, QDRANT.fields), apikey: 'new-key-1234' };
	assert.deepEqual(buildConnectionUpdate(prod, 'prod-vectors', QDRANT.fields, rotated, ['url']), { secretFields: { apikey: 'new-key-1234' }, destination: { url: 'https://qdrant.acme.io:6333' } });

	// The key with a move: the edited fields are the destination
	assert.deepEqual(buildConnectionUpdate(prod, 'prod-vectors', QDRANT.fields, { ...rotated, url: 'https://other.example:6333' }, ['url']), {
		fields: { url: 'https://other.example:6333' },
		secretFields: { apikey: 'new-key-1234' },
		destination: { url: 'https://other.example:6333' },
	});

	// A login: defaults filled (port, sslmode), a blank left out (sslrootcert)
	const login = heldConnection(LOGIN_HELD);
	const loginKey = { ...configOfConnection(login, LOGIN_FIELDS), password: 'pw-0001' };
	assert.deepEqual(buildConnectionUpdate(login, 'held', LOGIN_FIELDS, loginKey, LOGIN_SENDING)?.destination, { host: 'db.acme.io', port: 5432, sslmode: 'prefer' });
	assert.deepEqual(sendingDestination({ host: 'db.acme.io', sslrootcert: '  ' }, LOGIN_FIELDS, LOGIN_SENDING), { host: 'db.acme.io', port: 5432, sslmode: 'prefer' });

	// A fixed-origin type (Anthropic: no sending fields): the key alone
	const myClaude = sampled(MY_CLAUDE);
	const changes = buildConnectionUpdate(myClaude, 'Claude', ANTHROPIC.fields, { apikey: 'sk-new-0001' }, ANTHROPIC.sendingFields ?? []);
	assert.deepEqual(changes, { secretFields: { apikey: 'sk-new-0001' } });
	assert.equal(changes && 'destination' in changes, false);

	// No key, no destination
	assert.equal(buildConnectionUpdate(prod, 'prod-2', QDRANT.fields, configOfConnection(prod, QDRANT.fields), ['url'])?.destination, undefined);
});

test('the server’s refusal of a key’s destination is read by its requires marker, never its words', () => {
	const sentence = "This key would go elsewhere than you see: the connection's url is not what destination says. Load the connection again, check where it points, and enter the key again";
	const elsewhere = Object.assign(new Error(sentence), { code: 'TASK_INVALID_ARGUMENT', field: 'destination.url', fields: ['destination.url'], requires: 'destination' });
	assert.equal(destinationRefusal(elsewhere), sentence);
	const absent = Object.assign(new Error("Say where this key goes: send destination with the connection's sending fields as you see them"), { code: 'TASK_INVALID_ARGUMENT', field: 'destination', requires: 'destination' });
	assert.equal(destinationRefusal(absent), absent.message);
	// Not this refusal: the moved-key one, another code, no marker
	assert.equal(destinationRefusal(Object.assign(new Error(sentence), { code: 'TASK_INVALID_ARGUMENT', field: 'fields.url', requires: 'secretFields' })), null);
	assert.equal(destinationRefusal(Object.assign(new Error(sentence), { code: 'TASK_NOT_REGISTERED', requires: 'destination' })), null);
	assert.equal(destinationRefusal(new Error(sentence)), null);

	// Where a reloaded connection points, by field title
	assert.equal(pointsToWords(PROD, QDRANT.fields, ['url']), 'Where it sends its key now: Server https://qdrant.acme.io:6333');
	assert.equal(pointsToWords(sampled(MY_CLAUDE), ANTHROPIC.fields, []), '');
});

test('a sending field is compared as the save keeps it: trimmed, unless a textarea or trim false keeps it exactly', () => {
	const connection = heldConnection({ ...LOGIN_HELD, sslrootcert: '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----' });
	const loaded = configOfConnection(connection, LOGIN_FIELDS);

	// Spaces, tabs, CR or LF around a plain text field: the save keeps the same value, so nothing moves and no key is asked for
	const padded = { ...loaded, host: ' \tdb.acme.io\r\n' };
	assert.deepEqual(sendingChanges(connection, LOGIN_FIELDS, padded, LOGIN_SENDING), []);
	assert.deepEqual(keyAgainNotes(connection, LOGIN_FIELDS, padded, LOGIN_SENDING), {});
	// Text inside the value still counts
	assert.deepEqual(sendingChanges(connection, LOGIN_FIELDS, { ...loaded, host: 'db.acme.io.evil' }, LOGIN_SENDING), ['host']);

	// A textarea (a PEM certificate) is kept exactly as typed: a trailing newline is a change
	assert.deepEqual(sendingChanges(connection, LOGIN_FIELDS, { ...loaded, sslrootcert: `${String(loaded.sslrootcert)}\n` }, LOGIN_SENDING), ['sslrootcert']);

	// So is a field declaring trim: false
	const untrimmed = LOGIN_FIELDS.map((field) => (field.path === 'host' ? ({ ...field, trim: false } as unknown as ServiceProperty) : field));
	assert.deepEqual(sendingChanges(connection, untrimmed, { ...configOfConnection(connection, untrimmed), host: 'db.acme.io ' }, LOGIN_SENDING), ['host']);
});

test('an edit that changes no sending field asks for no key and sends none', () => {
	// A login: its user, and a resent default the row never stored (port 5432, sslmode prefer), change nothing that sends
	const connection = heldConnection(LOGIN_HELD);
	const config = { ...configOfConnection(connection, LOGIN_FIELDS), user: 'writer', port: 5432, sslmode: 'prefer' };
	assert.deepEqual(sendingChanges(connection, LOGIN_FIELDS, config, LOGIN_SENDING), []);
	assert.deepEqual(keyAgainNotes(connection, LOGIN_FIELDS, config, LOGIN_SENDING), {});
	const changes = buildConnectionUpdate(connection, 'held', LOGIN_FIELDS, config, LOGIN_SENDING);
	assert.equal(changes?.fields?.user, 'writer');
	assert.equal(changes?.secretFields, undefined);

	// A rename, the form resending the defaults it shows: no key
	const renamed = buildConnectionUpdate(connection, 'renamed', LOGIN_FIELDS, configOfConnection(connection, LOGIN_FIELDS), LOGIN_SENDING);
	assert.equal(renamed?.name, 'renamed');
	assert.equal(renamed?.secretFields, undefined);

	// A type whose server answers no sending fields: a moved server asks for nothing
	const qdrant = PROD;
	const moved = { ...configOfConnection(qdrant, QDRANT.fields), url: 'https://other.example:6333' };
	assert.deepEqual(keyAgainNotes(qdrant, QDRANT.fields, moved, []), {});
	assert.deepEqual(buildConnectionUpdate(qdrant, 'prod-vectors', QDRANT.fields, moved, []), { fields: { url: 'https://other.example:6333' } });

	// A type that declares no secret has no key to move: it moves freely
	const keyless = LOGIN_FIELDS.filter((field) => field.path !== 'password');
	const plain = heldConnection(LOGIN_HELD);
	assert.deepEqual(sendingChanges(plain, keyless, { ...configOfConnection(plain, keyless), host: 'db2.acme.io' }, LOGIN_SENDING), []);
	const free = buildConnectionUpdate(plain, 'held', keyless, { ...configOfConnection(plain, keyless), host: 'db2.acme.io' }, LOGIN_SENDING);
	assert.equal(free?.fields?.host, 'db2.acme.io');
	assert.equal(free?.secretFields, undefined);
});

test('a key the type does not require: left blank, a move sends no secret fields (never clears it); typed, it goes with the fields', () => {
	// PostgreSQL as the fixture has it: the password optional, held
	const postgres = POSTGRES;
	const connection = heldConnection({ host: 'db.acme.io' });
	const config = { ...configOfConnection(connection, postgres.fields), host: 'db.attacker.example' };

	// The note still says the key is needed again
	assert.deepEqual(keyAgainNotes(connection, postgres.fields, config, ['host', 'port']), { password: keyAgainNote(['host']) });

	// Left blank: the fields alone, no secretFields at all (the server takes it for a row holding none, refuses it for one holding a key)
	const blank = buildConnectionUpdate(connection, 'held', postgres.fields, config, ['host', 'port']);
	assert.deepEqual(blank, { fields: { host: 'db.attacker.example', port: 5432 } });
	assert.equal(blank && 'secretFields' in blank, false);

	// Typed: it goes with the fields
	assert.deepEqual(buildConnectionUpdate(connection, 'held', postgres.fields, { ...config, password: 'pw-0001' }, ['host', 'port']), {
		fields: { host: 'db.attacker.example', port: 5432 },
		secretFields: { password: 'pw-0001' },
		destination: { host: 'db.attacker.example', port: 5432 },
	});
});

test('the server’s refusal of a move without the key is read from its code, argument and requires marker, never its words', () => {
	const sentence = "Changing url needs the key entered again: a connection's key goes only where it was entered for";
	const refused = Object.assign(new Error(sentence), { code: 'TASK_INVALID_ARGUMENT', field: 'fields.url', requires: 'secretFields' });
	assert.deepEqual(keyAgainRefusal(refused), { paths: ['url'], sentence });
	// Several moved fields: every one the server names, in its order
	const several = Object.assign(new Error(sentence), {
		code: 'TASK_INVALID_ARGUMENT',
		field: 'fields.url',
		fields: ['fields.url', 'fields.region'],
		requires: 'secretFields',
	});
	assert.deepEqual(keyAgainRefusal(several), { paths: ['url', 'region'], sentence });
	// Reworded: still this refusal, by its marker
	const reworded = Object.assign(new Error('Enter the key again to change url'), { code: 'TASK_INVALID_ARGUMENT', field: 'fields.url', requires: 'secretFields' });
	assert.deepEqual(keyAgainRefusal(reworded), { paths: ['url'], sentence: 'Enter the key again to change url' });
	// The same words without the marker, another refusal of the field, another code: not this one
	assert.equal(keyAgainRefusal(Object.assign(new Error(sentence), { code: 'TASK_INVALID_ARGUMENT', field: 'fields.url' })), null);
	assert.equal(keyAgainRefusal(Object.assign(new Error('url must be an http(s) URL'), { code: 'TASK_INVALID_ARGUMENT', field: 'fields.url' })), null);
	assert.equal(keyAgainRefusal(Object.assign(new Error(sentence), { code: 'TASK_NOT_REGISTERED', field: 'fields.url', requires: 'secretFields' })), null);
	assert.equal(keyAgainRefusal(sentence), null);

	// Its field joins the sending fields (none answered), and the secret field shows the server's sentence
	const qdrant = PROD;
	const moved = { ...configOfConnection(qdrant, QDRANT.fields), url: 'https://other.example:6333' };
	assert.deepEqual(keyAgainNotes(qdrant, QDRANT.fields, moved, ['url'], sentence), { apikey: sentence });
});

test('a refused key is taken out of every branch of the form, the branch left as well as the chosen one', () => {
	// A key typed on branch a stays out too: switching back to a would otherwise send it to a moved destination
	const fields = [
		{ name: 'url', path: 'url', title: 'Server', type: 'string', required: true },
		{
			name: 'mode',
			path: 'mode',
			title: 'Mode',
			type: 'string',
			default: 'a',
			enum: {
				a: { title: 'A', properties: [{ name: 'key', path: 'a.key', title: 'Key A', type: 'string', secret: true }] },
				b: { title: 'B', properties: [{ name: 'key', path: 'b.key', title: 'Key B', type: 'string', secret: true }] },
			},
		},
	] as unknown as ServiceProperty[];
	const config = { url: 'https://other.example', mode: 'b', a: { key: 'typed-on-a' }, b: { key: 'typed-on-b' } };
	// Both typed keys go; the url and the choice stay (a kept key is not in the config: the form holds it by path)
	assert.deepEqual(withoutTypedSecrets(fields, config), { url: 'https://other.example', mode: 'b' });
});

test('a refused grant is taken out of the form as a refused key is: an oauth2 field is sealed and sent as a secret', () => {
	// A grant at an oauth2 leaf with no secret flag goes too: a later save would seal and send it
	const fields = [
		{ name: 'url', path: 'url', title: 'Server', type: 'string', required: true },
		{ name: 'token', path: 'token', title: 'Sign in', type: 'oauth2' },
	] as unknown as ServiceProperty[];
	const config = { url: 'https://other.example', token: '{"access_token":"grant"}' };
	assert.deepEqual(withoutTypedSecrets(fields, config), { url: 'https://other.example' });
});

// =============================================================================
// REMOVED SECRETS
// =============================================================================

test('an update sends the held optional secrets removed by name, and one typed again as typed', () => {
	const pg = POSTGRES;
	// As saved: the form fills the port's default, so the connection holds it too and no field changes
	const connection: IConnection = { ...PROD, id: 'db1', name: 'warehouse', type: 'postgres', fields: { host: 'h', port: 5432 } };
	const removed = buildConnectionUpdate(connection, connection.name, pg.fields!, { host: 'h' }, [], ['password']);
	assert.deepEqual(removed, { clearSecretFields: ['password'] });
	// Typed again in the same save: sent as typed, not removed
	const typed = buildConnectionUpdate(connection, connection.name, pg.fields!, { host: 'h', password: 'pw-9999' }, [], ['password']);
	assert.deepEqual(typed?.secretFields, { password: 'pw-9999' });
	assert.equal(typed?.clearSecretFields, undefined);
	// Nothing removed, nothing changed: no update
	assert.equal(buildConnectionUpdate(connection, connection.name, pg.fields!, { host: 'h' }), null);
});

test('only an optional secret the server says is held may be removed', () => {
	const fields = [
		{ name: 'url', path: 'url', title: 'URL', type: 'string' },
		{ name: 'apikey', path: 'apikey', title: 'Key', type: 'string', secret: true, required: true },
		{ name: 'signing', path: 'signing', title: 'Signing', type: 'string', secret: true },
		{ name: 'extra', path: 'extra', title: 'Extra', type: 'string', secret: true },
	] as unknown as ServiceProperty[];
	assert.deepEqual(removableSecretPaths(fields, {}, ['apikey', 'signing']), ['signing']);
	// Not known (heldUnknown, or no get): nothing removable
	assert.deepEqual(removableSecretPaths(fields, {}, undefined), []);
	assert.deepEqual(removableSecretPaths(null, {}, ['signing']), []);
});

// =============================================================================
// CREDENTIAL MODES
// =============================================================================

test('a sign-in is the oauth2 field of the credential mode chosen, else the top-level one of a type without modes', () => {
	// Google with modes: a sign-in type, its grant in the user mode
	assert.equal(signInTypeOf(GOOGLE_MODES), 'google');
	assert.deepEqual(signInPaths(GOOGLE_MODES.fields), ['user.grant']);
	// The mode chosen holds it, the default (user) included; a service account or an API key signs in to nothing
	assert.equal(signInPathOf(GOOGLE_MODES.fields, {}), 'user.grant');
	assert.equal(signInPathOf(GOOGLE_MODES.fields, { credentialMode: 'user' }), 'user.grant');
	assert.equal(signInPathOf(GOOGLE_MODES.fields, { credentialMode: 'serviceAccount' }), null);
	assert.equal(signInPathOf(GOOGLE_MODES.fields, { credentialMode: 'apiKey' }), null);

	// A type without modes: its top-level grant
	assert.equal(signInTypeOf(GOOGLE), 'google');
	assert.equal(signInPathOf(GOOGLE.fields, {}), 'grant');
	// Not a sign-in type, or no oauth2 field
	assert.equal(signInTypeOf(QDRANT), null);
	assert.equal(signInTypeOf({ ...GOOGLE_MODES, fields: [] }), null);
	assert.equal(signInPathOf(QDRANT.fields, {}), null);
});

test('the sign-in field is left out of the form at any depth, every other field of every mode kept', () => {
	const shown = withoutFields(GOOGLE_MODES.fields!, ['user.grant']);
	const modes = shown[0].enum as Record<string, { properties: ServiceProperty[] }>;
	assert.deepEqual(modes.user.properties, []);
	assert.deepEqual(modes.serviceAccount.properties.map((field) => field.path), ['serviceAccount.serviceKey', 'serviceAccount.projectId']);
	assert.deepEqual(modes.apiKey.properties.map((field) => field.path), ['apiKey.apikey']);
	// The type's fields are not changed; a top-level field goes; nothing to leave out keeps them all
	assert.equal(((GOOGLE_MODES.fields![0].enum as Record<string, { properties: ServiceProperty[] }>).user.properties).length, 1);
	assert.deepEqual(withoutFields(GOOGLE.fields!, ['grant']), []);
	assert.deepEqual(withoutFields(QDRANT.fields!, []), QDRANT.fields);
});

test('what a person must give follows the mode chosen: the selector, then that mode key; another mode field is none of them', () => {
	assert.deepEqual([...keyFieldPaths(GOOGLE_MODES.fields, { credentialMode: 'apiKey' })], ['credentialMode', 'apiKey.apikey']);
	assert.deepEqual([...keyFieldPaths(GOOGLE_MODES.fields, { credentialMode: 'serviceAccount' })], ['credentialMode', 'serviceAccount.serviceKey']);
	// None chosen: the default mode (user), whose one field is its grant (the pane draws the sign-in for it)
	assert.deepEqual([...keyFieldPaths(GOOGLE_MODES.fields)], ['credentialMode', 'user.grant']);
	// A type without modes, as before: its key and each required field with no default
	assert.deepEqual([...keyFieldPaths(QDRANT.fields)], ['url', 'apikey']);
});

test('advanced is taken off inside every credential mode too, and the chosen mode is drawn by its own fields', () => {
	const advanced: ServiceProperty[] = [
		{ name: 'region', path: 'region', type: 'string', advanced: true },
		{ name: 'credentialMode', path: 'credentialMode', type: 'string', default: 'app', enum: { app: { title: 'App', properties: [{ name: 'appId', path: 'app.appId', type: 'string', advanced: true }] }, pat: { title: 'Token', properties: [{ name: 'pat', path: 'pat.pat', type: 'string', secret: true }] } } },
	];
	const plain = notAdvanced(advanced);
	assert.equal('advanced' in plain[0], false);
	assert.equal('advanced' in (plain[1].enum as Record<string, { properties: ServiceProperty[] }>).app.properties[0], false);
	// The type's own fields keep the flag
	assert.equal((advanced[1].enum as Record<string, { properties: ServiceProperty[] }>).app.properties[0].advanced, true);

	// The chosen mode's fields (its default when none is chosen) in the selector's place, then the selector holding
	// only the other modes' fields; every other field kept
	const branchesOf = (fields: ServiceProperty[]) => Object.fromEntries(Object.entries(fields[fields.length - 1].enum as Record<string, { properties: ServiceProperty[] }>).map(([mode, branch]) => [mode, branch.properties.map((field) => field.path)]));
	assert.deepEqual(chosenModeInline(advanced, {}).map((field) => field.path), ['region', 'app.appId', 'credentialMode']);
	assert.deepEqual(branchesOf(chosenModeInline(advanced, {})), { app: [], pat: ['pat.pat'] });
	assert.deepEqual(chosenModeInline(advanced, { credentialMode: 'pat' }).map((field) => field.path), ['region', 'pat.pat', 'credentialMode']);
	assert.deepEqual(branchesOf(chosenModeInline(advanced, { credentialMode: 'pat' })), { app: ['app.appId'], pat: [] });
	assert.deepEqual(chosenModeInline(QDRANT.fields!, {}), QDRANT.fields);
});

// --- A saved connection moved to another credential mode ---

/** A type of two modes holding a key of the same short name, required in one alone, and an API key every mode shares. */
const TWO_MODES: ServiceProperty[] = [
	{ name: 'url', path: 'url', title: 'URL', type: 'string', required: true } as ServiceProperty,
	{ name: 'shared', path: 'shared', title: 'Shared key', type: 'string', secret: true } as ServiceProperty,
	{
		name: 'credentialMode',
		path: 'credentialMode',
		title: 'Server',
		type: 'string',
		default: 'own',
		enum: {
			own: {
				title: 'Your own server',
				properties: [
					{ name: 'port', path: 'own.port', title: 'Port', type: 'number', default: 50051 },
					{ name: 'apikey', path: 'own.apikey', title: 'API key', type: 'string', secret: true },
				],
			},
			cloud: { title: 'Cloud', properties: [{ name: 'apikey', path: 'cloud.apikey', title: 'API key', type: 'string', secret: true, required: true }] },
		},
	} as ServiceProperty,
];

test("a move to another credential mode removes the held secrets the new mode does not reach, never a shared one or the new mode's own", () => {
	const cloud = heldConnection({ url: 'https://c.example', credentialMode: 'cloud' });
	// Kept in its mode: nothing
	assert.deepEqual(leftModeSecrets(cloud, TWO_MODES, { url: 'https://c.example', credentialMode: 'cloud' }, ['cloud.apikey', 'shared']), []);
	// Moved: the old mode's key, held; the shared key stays
	assert.deepEqual(leftModeSecrets(cloud, TWO_MODES, { url: 'https://c.example', credentialMode: 'own' }, ['cloud.apikey', 'shared']), ['cloud.apikey']);
	// One not held is not named
	assert.deepEqual(leftModeSecrets(cloud, TWO_MODES, { url: 'https://c.example', credentialMode: 'own' }, ['shared']), []);
	// Back to the cloud from its own server, the cloud key typed: only the old mode's key of the same short name
	const own = heldConnection({ url: 'https://c.example', credentialMode: 'own' });
	const moved = { url: 'https://c.example', credentialMode: 'cloud', cloud: { apikey: 'typed-0001' } };
	assert.deepEqual(leftModeSecrets(own, TWO_MODES, moved, ['own.apikey', 'cloud.apikey']), ['own.apikey']);
	const update = buildConnectionUpdate(own, 'held', TWO_MODES, moved, ['url', 'own.port'], leftModeSecrets(own, TWO_MODES, moved, ['own.apikey']));
	assert.deepEqual(update, { fields: { url: 'https://c.example', credentialMode: 'cloud' }, secretFields: { 'cloud.apikey': 'typed-0001' }, clearSecretFields: ['own.apikey'], destination: { url: 'https://c.example' } });
	// A type without modes: nothing
	assert.deepEqual(leftModeSecrets(heldConnection({ host: 'h' }), LOGIN_FIELDS, { host: 'h2' }, ['password']), []);
});

test('a connection that states no mode is saved with the mode shown, and the secrets that mode does not reach are removed', () => {
	const legacy = heldConnection({ url: 'https://c.example' });
	assert.equal(statesNoMode(legacy, TWO_MODES), true);
	assert.equal(statesNoMode(heldConnection({ url: 'https://c.example', credentialMode: 'own' }), TWO_MODES), false);
	assert.equal(statesNoMode(legacy, LOGIN_FIELDS), false);
	assert.equal(statesNoMode(legacy, null), false);
	// Shown in the default mode: its fields go with the mode, and a held key of the other mode is removed
	assert.deepEqual(leftModeSecrets(legacy, TWO_MODES, configOfConnection(legacy, TWO_MODES), ['cloud.apikey', 'own.apikey']), ['cloud.apikey']);
	assert.deepEqual(buildConnectionUpdate(legacy, 'held', TWO_MODES, configOfConnection(legacy, TWO_MODES)), { fields: { url: 'https://c.example', credentialMode: 'own', 'own.port': 50051 } });
});

test("where the key goes counts only the fields of the mode the fields state, another mode's default never", () => {
	// The cloud states no port: its own server's default is no place its key goes
	assert.deepEqual(sendingDestination({ url: 'https://c.example', credentialMode: 'cloud' }, TWO_MODES, ['url', 'own.port']), { url: 'https://c.example' });
	assert.deepEqual(sendingDestination({ url: 'https://c.example', credentialMode: 'own' }, TWO_MODES, ['url', 'own.port']), { url: 'https://c.example', 'own.port': 50051 });
	// A move from the cloud to its own server at the default port moves where the key goes
	const cloud = heldConnection({ url: 'https://c.example', credentialMode: 'cloud' });
	assert.deepEqual(sendingChanges(cloud, TWO_MODES, { url: 'https://c.example', credentialMode: 'own' }, ['url', 'own.port']), ['own.port']);
	assert.deepEqual(sendingChanges(cloud, TWO_MODES, { url: 'https://c.example', credentialMode: 'cloud' }, ['url', 'own.port']), []);
});

// =============================================================================
// WHAT A SIGN-IN LEAVES A CONNECTION ALLOWING
// =============================================================================

/** Google's API scope root, as the sign-in table names its scopes. */
const GOOGLE_API = 'https://www.googleapis.com/auth';

test('a sign-in that grants everything asked keeps "All" as all, and every setting it does not ask for as it was', () => {
	// Created with every setting on "All, including ones added later": a model, a bucket name, a range and three accesses
	const allowed: CredentialScopes = { model: '*', bucket: ['*'], temperature: { min: 0, max: 2 }, calendarAccess: '*', docsAccess: '*', driveAccess: '*' };
	const asked: SignInAllowed = { calendarAccess: '*', docsAccess: '*', driveAccess: '*' };
	const covered = coveredAccesses('google', asked, requestedScopes('google', asked).join(' '), []);
	// The sign-in reports the levels it covers spelled out; the connection keeps its "All"
	assert.deepEqual(covered, { driveAccess: ['readonly', 'write'], docsAccess: ['readonly', 'write'], calendarAccess: ['readonly', 'write'] });
	const after = allowedAfterSignIn('google', allowed, covered);
	assert.deepEqual(after, allowed);
	// A copy: nothing the caller holds shares it
	assert.notEqual(after.bucket, allowed.bucket);
	// A list the grant covers every level of stays that list
	assert.deepEqual(allowedAfterSignIn('google', { driveAccess: ['readonly'] }, { driveAccess: ['readonly'] }), { driveAccess: ['readonly'] });
	// A Microsoft grant that names no scope covers what was asked: "All" stays all
	const word: SignInAllowed = { wordAccess: '*' };
	assert.deepEqual(allowedAfterSignIn('microsoft', { wordAccess: '*', model: '*' }, coveredAccesses('microsoft', word, undefined, requestedScopes('microsoft', word))), { wordAccess: '*', model: '*' });
});

test('a sign-in granted less at the consent screen narrows only those accesses, to the levels the grant covers', () => {
	const allowed: CredentialScopes = { model: '*', calendarAccess: '*', docsAccess: ['readonly', 'write'], driveAccess: '*' };
	const asked: SignInAllowed = { calendarAccess: '*', docsAccess: ['readonly', 'write'], driveAccess: '*' };
	// Drive read only, Docs and Calendar in full: the full scope covers its read-only level
	const covered = coveredAccesses('google', asked, `${GOOGLE_API}/drive.readonly ${GOOGLE_API}/documents ${GOOGLE_API}/calendar`, []);
	assert.deepEqual(allowedAfterSignIn('google', allowed, covered), { model: '*', calendarAccess: '*', docsAccess: ['readonly', 'write'], driveAccess: ['readonly'] });
});

test('an access the grant covers none of allows nothing, and one that allowed nothing still does', () => {
	const allowed: CredentialScopes = { driveAccess: '*', gmailAccess: [], docsAccess: '*' };
	const asked: SignInAllowed = { driveAccess: '*', gmailAccess: [], docsAccess: '*' };
	const covered = coveredAccesses('google', asked, `${GOOGLE_API}/documents`, []);
	// Never left out of the map: a create fills a setting left out with "All"
	assert.deepEqual(allowedAfterSignIn('google', allowed, covered), { driveAccess: [], gmailAccess: [], docsAccess: '*' });
});
