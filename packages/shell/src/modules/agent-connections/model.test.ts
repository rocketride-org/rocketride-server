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
 * node:test suite for the Agent Connections model: level keys, what a
 * connection allows, the connection panel's footer, dirty state, test
 * verdict and the create / update it sends (the key again on a move, its
 * destination, removed secrets), a storage connection's reach, the server's
 * scope admission, and the delete confirmation. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { ServiceProperty } from 'rocketride';

import type { IConnection, IConnectionType } from './api';
import {
	EVERY_SCOPE,
	SAVE_BEFORE_TEST_HINT,
	buildConnectionCreate,
	buildConnectionUpdate,
	configOfConnection,
	connectionDraftDirty,
	deleteConfirmMessage,
	destinationRefusal,
	everyScopeHelp,
	everyScopeLabel,
	footerVerbs,
	formFieldsFor,
	keptScopes,
	keyAgainNote,
	keyAgainNotes,
	keyAgainRefusal,
	levelKey,
	missingScopes,
	pointsToWords,
	removableSecretPaths,
	savedWithWarnings,
	scopeAdmitted,
	scopeChoiceOf,
	scopeWordsOf,
	sendingChanges,
	sendingDestination,
	shownVerdict,
	testVerb,
	withoutTypedSecrets,
	withScopeChoice,
} from './model';
import { CONNECTIONS, DEV, TYPES } from './sampleWorkspace';

// =============================================================================
// FIXTURES
// =============================================================================

/** The person's own Qdrant connection, holding its key (the sample workspace has none of their own). */
const PROD: IConnection = { id: 'p1', name: 'prod-vectors', type: 'qdrant', level: { kind: 'user' }, ownerName: 'Rod', origin: 'https://qdrant.acme.io:6333', fields: { url: 'https://qdrant.acme.io:6333' }, secretsSet: ['apikey'], secretHint: '7c2e', status: 'active', canEdit: true };

/**
 * A connection of the sample workspace as the screens see it (used counts aside).
 *
 * @param id - The connection.
 * @returns It.
 */
function sampled(id: string): IConnection {
	const found = CONNECTIONS.find((connection) => connection.id === id);
	assert.ok(found, `no connection ${id}`);
	const { secrets: _secrets, ...connection } = found;
	return { ...connection, canEdit: true };
}

/** The sample workspace's team Qdrant (team-vectors) and the person's Anthropic key (MyClaude). */
const TEAM_VECTORS = 'c5';
const MY_CLAUDE = 'c1';

const QDRANT = TYPES.find((type) => type.type === 'qdrant')!;
const ANTHROPIC = TYPES.find((type) => type.type === 'anthropic')!;

/** PostgreSQL: several plain fields and an optional password (the sample workspace has no database). */
const POSTGRES: IConnectionType = {
	type: 'postgres',
	label: 'PostgreSQL',
	fields: [
		{ name: 'host', path: 'host', title: 'Host', type: 'string', placeholder: 'db.example.com' },
		{ name: 'port', path: 'port', title: 'Port', type: 'number', default: 5432 },
		{ name: 'user', path: 'user', title: 'User', type: 'string' },
		{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true },
	] as ServiceProperty[],
};

/** Qdrant's fields as the server answers them: with `scopes`, the collections a connection allows. */
const SCOPED_FIELDS: ServiceProperty[] = [...QDRANT.fields!, { name: 'scopes', path: 'scopes', title: 'Collections', type: 'array', item: { name: 'collection', type: 'string', title: 'Collection' }, default: [] } as unknown as ServiceProperty];

// =============================================================================
// LEVELS
// =============================================================================

test('a level’s key names its kind, a team by its id', () => {
	assert.equal(levelKey({ kind: 'user' }), 'user');
	assert.equal(levelKey({ kind: 'team', teamId: DEV.id }), `team:${DEV.id}`);
	assert.equal(levelKey({ kind: 'org' }), 'org');
});

// =============================================================================
// WHAT A CONNECTION ALLOWS
// =============================================================================

test('what a connection allows is the server’s: one that lists nothing allows nothing', () => {
	const needsDocs = { scopes: ['read', 'docs'] };
	const base = PROD;
	// The server always says what a connection allows
	assert.deepEqual(missingScopes({ ...base, grants: [] }, needsDocs, QDRANT), ['read', 'docs']);
	assert.deepEqual(missingScopes({ ...base, grants: ['docs'] }, needsDocs, QDRANT), ['read']);
	assert.deepEqual(missingScopes({ ...base, grants: ['docs', 'read', 'more'] }, needsDocs, QDRANT), []);
	// A node that needs nothing is never missing anything
	assert.deepEqual(missingScopes({ ...base, grants: [] }, { scopes: [] }, QDRANT), []);
});

test('a type with scopes: the connection opens with what it allows, and an update replaces it', () => {
	const connection = { ...PROD, fields: { url: 'https://qdrant.acme.io:6333', scopes: ['docs'] }, grants: ['docs'] };
	const config = configOfConnection(connection, SCOPED_FIELDS);
	assert.deepEqual(config, { url: 'https://qdrant.acme.io:6333', scopes: ['docs'] });
	// Opened and saved untouched: nothing to send, whatever order the server answered the fields in
	assert.equal(buildConnectionUpdate({ ...connection, fields: { scopes: ['docs'], url: 'https://qdrant.acme.io:6333' } }, 'prod-vectors', SCOPED_FIELDS, config), null);
	// A collection added: the fields go whole, the scopes among them, beside what was loaded; the kept key is not sent
	assert.deepEqual(buildConnectionUpdate(connection, 'prod-vectors', SCOPED_FIELDS, { ...config, scopes: ['docs', 'invoices'] }), { fields: { url: 'https://qdrant.acme.io:6333', scopes: ['docs', 'invoices'] }, scopesLoaded: ['docs'] });
	// Every collection removed: an empty list, and the server takes away only what was loaded
	assert.deepEqual(buildConnectionUpdate(connection, 'prod-vectors', SCOPED_FIELDS, { ...config, scopes: [] }), { fields: { url: 'https://qdrant.acme.io:6333', scopes: [] }, scopesLoaded: ['docs'] });
	// A new connection sends them with its fields
	assert.deepEqual(buildConnectionCreate('qdrant', { kind: 'user' }, 'new', SCOPED_FIELDS, { url: 'https://q.example:6333', apikey: 'k-12345', scopes: ['docs'] }).fields, { url: 'https://q.example:6333', scopes: ['docs'] });
});

// =============================================================================
// THE CONNECTION PANEL
// =============================================================================

test('the footer: Delete only when editing, the primary verb only once dirty', () => {
	assert.deepEqual(footerVerbs(false, false), { del: false, primary: null });
	assert.deepEqual(footerVerbs(false, true), { del: false, primary: 'Add connection' });
	assert.deepEqual(footerVerbs(true, false), { del: true, primary: null });
	assert.deepEqual(footerVerbs(true, true), { del: true, primary: 'Save' });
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
	const initial = connection.secretsSet;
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

test('an update sends only what changed; a kept secret is never sent', () => {
	const connection = PROD;
	const config = configOfConnection(connection, QDRANT.fields);
	// Nothing changed
	assert.equal(buildConnectionUpdate(connection, 'prod-vectors', QDRANT.fields, config), null);
	// A rename alone
	assert.deepEqual(buildConnectionUpdate(connection, ' prod-2 ', QDRANT.fields, config), { name: 'prod-2' });
	// A replaced key goes as a secret, nothing else
	assert.deepEqual(buildConnectionUpdate(connection, 'prod-vectors', QDRANT.fields, { ...config, apikey: 'new-key-1234' }), { secretFields: { apikey: 'new-key-1234' } });
	// A moved server is its field, and only its field: where requests go is the type's to say, never a sent origin
	assert.deepEqual(buildConnectionUpdate(connection, 'prod-vectors', QDRANT.fields, { ...config, url: 'https://other.example:6333' }), { fields: { url: 'https://other.example:6333' } });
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
 * A saved connection of a class's type, holding its key.
 *
 * @param held - Its fields.
 * @param secret - Its secret field.
 * @returns The connection.
 */
function heldConnection(held: Record<string, unknown>, secret: string): IConnection {
	return { id: 'k1', type: 'kind', name: 'held', level: { kind: 'user' }, ownerName: 'Rod', origin: '', fields: { ...held }, secretsSet: [secret], status: 'active', canEdit: true };
}

for (const sendingClass of SENDING_CLASSES) {
	test(`an edit of ${sendingClass.name} needs the key entered again, and carries it`, () => {
		const { fields, sendingFields, held, edit, moved, secret } = sendingClass;
		const connection = heldConnection(held, secret);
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
	const login = heldConnection(LOGIN_HELD, 'password');
	const loginKey = { ...configOfConnection(login, LOGIN_FIELDS), password: 'pw-0001' };
	assert.deepEqual(buildConnectionUpdate(login, 'held', LOGIN_FIELDS, loginKey, LOGIN_SENDING)?.destination, { host: 'db.acme.io', port: 5432, sslmode: 'prefer' });
	assert.deepEqual(sendingDestination({ host: 'db.acme.io', sslrootcert: '  ' }, LOGIN_FIELDS, LOGIN_SENDING), { host: 'db.acme.io', port: 5432, sslmode: 'prefer' });

	// A fixed-origin type (Anthropic: no sending fields): the key alone
	const myClaude = sampled(MY_CLAUDE);
	const changes = buildConnectionUpdate(myClaude, 'MyClaude', ANTHROPIC.fields, { apikey: 'sk-new-0001' }, ANTHROPIC.sendingFields ?? []);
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
	const connection = heldConnection({ ...LOGIN_HELD, sslrootcert: '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----' }, 'password');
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
	const connection = heldConnection(LOGIN_HELD, 'password');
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

	// A type whose server answers no sending fields (one before them): a moved server asks for nothing, as before
	const qdrant = PROD;
	const moved = { ...configOfConnection(qdrant, QDRANT.fields), url: 'https://other.example:6333' };
	assert.deepEqual(keyAgainNotes(qdrant, QDRANT.fields, moved, []), {});
	assert.deepEqual(buildConnectionUpdate(qdrant, 'prod-vectors', QDRANT.fields, moved, []), { fields: { url: 'https://other.example:6333' } });

	// A connection holding no secret moves freely
	const keyless = { ...heldConnection(LOGIN_HELD, 'password'), secretsSet: [] };
	assert.equal(buildConnectionUpdate(keyless, 'held', LOGIN_FIELDS, { ...configOfConnection(keyless, LOGIN_FIELDS), host: 'db2.acme.io' }, LOGIN_SENDING)?.secretFields, undefined);
});

test('a key the type does not require: left blank, a move sends no secret fields (never clears it); typed, it goes with the fields', () => {
	// PostgreSQL as the fixture has it: the password optional, held
	const postgres = POSTGRES;
	const connection = heldConnection({ host: 'db.acme.io' }, 'password');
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
	// Failing first (CodeRabbit round 2, #3745): only the chosen branch's key went, so a key typed on branch a stayed,
	// and switching back to a could send it to a moved destination without being entered again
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
	// Failing first (CodeRabbit T26, #3745): only `secret`-flagged leaves went, so a grant at an unflagged oauth2
	// leaf stayed in the form and a later save sent it (buildCreateInput seals it) to the current destination
	const fields = [
		{ name: 'url', path: 'url', title: 'Server', type: 'string', required: true },
		{ name: 'token', path: 'token', title: 'Sign in', type: 'oauth2' },
	] as unknown as ServiceProperty[];
	const config = { url: 'https://other.example', token: '{"access_token":"grant"}' };
	assert.deepEqual(withoutTypedSecrets(fields, config), { url: 'https://other.example' });
});

test('a create splits secret and non-secret fields at the panel’s level', () => {
	const input = buildConnectionCreate('qdrant', { kind: 'team', teamId: DEV.id }, 'new-vectors', QDRANT.fields!, { url: 'https://q.example:6333', apikey: 'k-12345' });
	assert.deepEqual(input, { type: 'qdrant', level: { kind: 'team', teamId: DEV.id }, name: 'new-vectors', fields: { url: 'https://q.example:6333' }, secretFields: { apikey: 'k-12345' } });
});

// =============================================================================
// THE DELETE CONFIRMATION
// =============================================================================

test('the delete confirmation says how many uses resolve to the connection, and where they go', () => {
	const connection = sampled(TEAM_VECTORS);
	assert.equal(deleteConfirmMessage({ ...connection, usedBy: 0 }), 'team-vectors will be deleted.');
	assert.equal(deleteConfirmMessage({ ...connection, usedBy: 1 }), 'team-vectors will be deleted. The 1 use that resolves to it goes to the next connection in line, or will need setting up.');
	assert.equal(deleteConfirmMessage({ ...connection, usedBy: 3 }), 'team-vectors will be deleted. The 3 uses that resolve to it go to the next connection in line, or will need setting up.');
	// Uncounted: said as unused
	assert.equal(deleteConfirmMessage({ ...connection, usedBy: undefined }), 'team-vectors will be deleted.');
});

// =============================================================================
// A STORAGE CONNECTION'S REACH
// =============================================================================

/** A storage type's fields: an endpoint, and its buckets list (titled as the shipped s3's). */
const BUCKET_FIELDS = [
	{ name: 'endpoint', path: 'endpoint', type: 'string', title: 'Endpoint' },
	{ name: 'scopes', path: 'scopes', type: 'array', title: 'Buckets', item: { name: 'bucket', type: 'string', title: 'Bucket' } },
] as unknown as ServiceProperty[];

const BUCKETS = { type: 's3', label: 'Amazon S3', fields: BUCKET_FIELDS, scopePatterns: true };

test("a storage connection's reach is an on/off control, labelled and helped in the type's own words", () => {
	const words = scopeWordsOf(BUCKET_FIELDS)!;
	assert.deepEqual(words, { one: 'bucket', many: 'buckets' });
	assert.equal(everyScopeLabel(words), 'Every bucket in the account');
	assert.equal(everyScopeHelp(words), 'This connection may reach any bucket the key can. Leave off to list buckets.');
	const containers = { one: 'container', many: 'containers' };
	assert.equal(everyScopeLabel(containers), 'Every container in the account');
	assert.equal(everyScopeHelp(containers), 'This connection may reach any container the key can. Leave off to list containers.');
});

test('"*" among the scopes is every bucket (on); a type that takes no patterns has no control', () => {
	assert.equal(scopeChoiceOf(BUCKETS, { scopes: ['logs-*', 'photos'] }), 'named');
	assert.equal(scopeChoiceOf(BUCKETS, { scopes: [EVERY_SCOPE] }), 'every');
	assert.equal(scopeChoiceOf(BUCKETS, { scopes: ['photos', EVERY_SCOPE] }), 'every');
	assert.equal(scopeChoiceOf(BUCKETS, {}), 'named');
	assert.equal(scopeChoiceOf({ ...BUCKETS, scopePatterns: undefined }, { scopes: [EVERY_SCOPE] }), null);
	assert.equal(scopeChoiceOf({ ...BUCKETS, fields: [BUCKET_FIELDS[0]] }, {}), null);
	assert.equal(scopeChoiceOf(undefined, {}), null);
});

test('on, every bucket is "*" in place of the list; off, the named ones come back as they were', () => {
	const every = withScopeChoice({ endpoint: 'https://s3.example.com', scopes: ['logs-*'] }, 'every', ['logs-*']);
	assert.deepEqual(every, { endpoint: 'https://s3.example.com', scopes: ['*'] });
	assert.deepEqual(withScopeChoice(every, 'named', ['logs-*', 'photos']).scopes, ['logs-*', 'photos']);
	// a connection that held only "*" names none when turned off
	assert.deepEqual(withScopeChoice(every, 'named', ['*']).scopes, []);
	// the form draws no list while it is on
	assert.deepEqual(formFieldsFor(BUCKET_FIELDS, 'every').map((field) => field.path), ['endpoint']);
	assert.deepEqual(formFieldsFor(BUCKET_FIELDS, 'named').map((field) => field.path), ['endpoint', 'scopes']);
	assert.deepEqual(formFieldsFor(BUCKET_FIELDS, null).map((field) => field.path), ['endpoint', 'scopes']);
});

test('a saved connection naming buckets beside "*" keeps them aside; a save that comes back with one added keeps that too', () => {
	// Opened holding logs-* and every bucket: logs-* is kept for the toggle's off; one holding only "*" keeps none
	assert.deepEqual(keptScopes([], ['logs-*', EVERY_SCOPE]), ['logs-*']);
	assert.deepEqual(keptScopes([], [EVERY_SCOPE]), []);
	assert.deepEqual(keptScopes([], undefined), []);
	// Kept logs, saved with every bucket on while photos was allowed elsewhere: both come back, logs first, each once
	assert.deepEqual(keptScopes(['logs'], [EVERY_SCOPE, 'photos', 'logs']), ['logs', 'photos']);
	assert.deepEqual(withScopeChoice({ scopes: [EVERY_SCOPE, 'photos'] }, 'named', keptScopes(['logs'], [EVERY_SCOPE, 'photos'])).scopes, ['logs', 'photos']);
});

test('what a connection allows admits a bucket by its own name or by a pattern it lists, on every type', () => {
	const conn = (grants: string[]): IConnection => ({ ...PROD, type: 's3', grants });
	const photos = { scopes: ['photos'] };
	// Every bucket in the account: nothing missing; a named grant as the control
	assert.deepEqual(missingScopes(conn([EVERY_SCOPE]), photos, BUCKETS), []);
	assert.deepEqual(missingScopes(conn(['photos']), photos, BUCKETS), []);
	assert.deepEqual(missingScopes(conn(['logs']), photos, BUCKETS), ['photos']);
	// A node's target holding a pattern character names no bucket: neither the same pattern nor "*" admits it
	assert.deepEqual(missingScopes(conn(['logs-*']), { scopes: ['logs-*', 'logs-2*'] }, BUCKETS), ['logs-*', 'logs-2*']);
	assert.deepEqual(missingScopes(conn([EVERY_SCOPE]), { scopes: ['logs-2*'] }, BUCKETS), ['logs-2*']);
	// A narrower pattern the API set admits the names it matches, as the server's rule does
	assert.deepEqual(missingScopes(conn(['logs-*']), { scopes: ['logs-2024'] }, BUCKETS), []);
	// A type not flagged as taking patterns reads "*" as a pattern too: the rule is one for every type
	assert.deepEqual(missingScopes(conn([EVERY_SCOPE]), photos, { ...BUCKETS, scopePatterns: undefined }), []);
	assert.deepEqual(missingScopes(conn([EVERY_SCOPE]), photos, undefined), []);

	// A per-call node lists its names and the server's mark, which is no target. Failing first: the mark holds a
	// '/', so it was admitted by nothing and every connection with a list showed the node as missing access
	const perCall = { scopes: ['read', '/per-call'] };
	assert.deepEqual(missingScopes(conn(['read', 'photos']), perCall, BUCKETS), []);
	assert.deepEqual(missingScopes(conn(['read', 'logs-*']), perCall, BUCKETS), []);
	// The server's rule: a connection that lists nothing beyond the names the node asks for lists no target
	assert.deepEqual(missingScopes(conn(['read']), perCall, BUCKETS), ['/per-call']);
	assert.deepEqual(missingScopes(conn([]), perCall, BUCKETS), ['read', '/per-call']);
	assert.deepEqual(missingScopes(conn(['photos']), perCall, BUCKETS), ['read']);
});

// The server's own cases (packages/ai/tests/ai/common/test_scopes.py), so the panel's verdict and the
// server's (ai.common.scopes.scopes_admit) cannot drift apart unseen.

/** Patterns, the names each admits and those it does not (the server's SCOPE_PATTERNS). */
const SCOPE_PATTERNS: Array<[string, string[], string[]]> = [
	['logs-*', ['logs-a', 'logs-', 'logs-2026.01'], ['log', 'xlogs-a', 'logsa']],
	['*', ['a', '$web', 'my-bucket'], []],
	['[ab]*', ['a', 'bx'], ['c', 'xa']],
	['[!x]?', ['ab', '$w'], ['xb', 'a', 'abc']],
	['a[0-9]b', ['a5b'], ['aab', 'a55b']],
	['[a-c-]x', ['bx', '-x'], ['dx']],
	['$web', ['$web'], ['web', 'xweb']],
	['logs-??', ['logs-ab'], ['logs-a', 'logs-abc']],
	['logs-?', ['logs-a'], ['logs-ab']],
	['[ab]-x', ['b-x'], ['c-x']],
	['db*prod', ['dbXprod', 'db_test_prod'], ['db*prod', 'dbprodx']],
];

/** Entries written as patterns that are not one (the server's BROKEN_PATTERNS): each admits nothing, its own text included. */
const BROKEN_PATTERNS = ['[ab', 'a]', '[]', '[!]', '[z-a]', '[a-9]', '[a b]', 'a[[b]'];

/** Entries, a target, and the server's verdict (the server's scopes_admit cases). */
const ADMISSIONS: Array<[string[], string, boolean]> = [
	// A name or a pattern the list holds
	[['*'], 'any-bucket', true],
	[['logs-*'], 'logs-2026', true],
	[['docs'], 'docs', true],
	[['docs', 'logs-*'], 'reports', false],
	[[], 'docs', false],
	// A target holding a pattern character: neither the same pattern nor "*" admits it
	[['logs-*'], 'logs-a', true],
	[['logs-*'], 'log', false],
	[['logs-*'], 'logs-*', false],
	[['*'], 'logs-*', false],
	[['logs-*'], 'logs-b*', false],
	// An entry with no pattern character admits only its own name
	[['docs'], 'docsx', false],
	[['docs'], 'doc', false],
	[['docs'], 'Docs', false],
	// The many-stars pattern the server matches in linear time
	[['*a*a*a*a*a*a*a*a*a*a*b'], 'a'.repeat(40), false],
	[['*a*a*a*a*a*a*a*a*a*a*b'], `${'a'.repeat(40)}b`, true],
	// A name with no "/", "\\", "%" or control character is a usable target
	...['docs', 'My Collection', 'gmail.send', 'a.b', '...', 'Ünïcode'].map((name): [string[], string, boolean] => [[name], name, true]),
	// A target holding a pattern character, by the identical entry, "*", or both
	...['db*prod', 'db?prod', 'db[prod', 'db]prod', '[ab]', '*'].flatMap((target): Array<[string[], string, boolean]> => [
		[[target], target, false],
		[['*'], target, false],
		[[target, '*'], target, false],
	]),
	// A target no grant may name: a dot segment, a path separator, an escape, a control character, empty
	...['.', '..', 'a/b', 'a\\b', 'a%62', 'a\nb', 'a\x7fb', ''].flatMap((target): Array<[string[], string, boolean]> => [
		[['*'], target, false],
		[[target, '*'], target, false],
	]),
	// Each pattern's names, and the names it does not admit
	...SCOPE_PATTERNS.flatMap(([pattern, names, others]): Array<[string[], string, boolean]> => [
		...names.map((name): [string[], string, boolean] => [[pattern], name, true]),
		...others.map((name): [string[], string, boolean] => [[pattern], name, false]),
	]),
	// A pattern stored broken admits nothing, its own text included
	...BROKEN_PATTERNS.flatMap((pattern): Array<[string[], string, boolean]> => [
		[[pattern], 'a', false],
		[[pattern], pattern, false],
	]),
];

test("the panel's admission gives the server's verdict for every entry and target, whatever the type's pattern flag", () => {
	for (const [allowed, target, admitted] of ADMISSIONS) {
		for (const patterns of [true, false]) {
			assert.equal(scopeAdmitted(allowed, target, patterns), admitted, `${JSON.stringify(allowed)} admits ${JSON.stringify(target)} (patterns ${patterns})`);
		}
	}
});

test('a save that stood with warnings says it was saved or added, then each warning in the server’s words', () => {
	const warnings = ['The custom endpoint is used and the region "eu" is not.', 'Another.'];
	assert.equal(savedWithWarnings(false, warnings), 'Saved. The custom endpoint is used and the region "eu" is not. Another.');
	assert.equal(savedWithWarnings(true, warnings.slice(0, 1)), 'Added. The custom endpoint is used and the region "eu" is not.');
});

test('an update sends the held optional secrets removed by name, and one typed again as typed', () => {
	const pg = POSTGRES;
	// As saved: the form fills the port's default, so the connection holds it too and no field changes
	const connection: IConnection = { ...PROD, id: 'db1', name: 'warehouse', type: 'postgres', origin: '', fields: { host: 'h', port: 5432 }, secretsSet: ['password'] };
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
