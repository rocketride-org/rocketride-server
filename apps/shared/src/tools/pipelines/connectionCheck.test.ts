// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the one check that decides whether a node's
 * connection can serve it (the canvas gear, the node panel's Save message
 * and the "Connections required" dialog), the action each reason offers,
 * and the name a new node starts with. The shell's connection functions are
 * stood in as the shell's contract describes them; this suite proves the
 * canvas's rules around them. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { ADD_CONNECTION, EDIT_CONNECTION, VIEW_CONNECTION, allowedFor, connectionActionOf, connectionNameOf, connectionsBasis, credentialEntryOf, credentialsOf, gearOf, nameAfterPaneSave, nodeConnectionProblem, nodeSaveVerdictOf, serverWordOf, standingRefusal, withConnectionDefaults, withConnectionName, withInitialConnection } from './connectionCheck';
import { sentenceOf } from './authRequired';
import { installConnectionStandIns, connectionOf, ANTHROPIC_TYPE } from './connectionStandIns.testkit';

installConnectionStandIns();

// =============================================================================
// Fixtures
// =============================================================================

/** A service that takes an Anthropic connection. */
const LLM = credentialsOf({ title: 'Anthropic', credentials: { type: 'anthropic', label: 'Anthropic' } });

/** The person's own, active connection called Claude. */
const MINE = connectionOf({ id: 'c-1', name: 'Claude', canEdit: true });

/** The team's connection called Team Claude, not the person's to edit. */
const TEAMS = connectionOf({ id: 'c-2', name: 'Team Claude', canEdit: false, level: 'team' });

/** A disabled connection of the person's. */
const DISABLED = connectionOf({ id: 'c-3', name: 'Old', status: 'disabled', canEdit: true });

/** A connection that needs signing in again. */
const SIGNED_OUT = connectionOf({ id: 'c-4', name: 'Signed out', status: 'auth_required', canEdit: false });

/** Every connection the person can see. */
const ALL = [MINE, TEAMS, DISABLED, SIGNED_OUT];

/** The person's own Google sign-in, which their Gmail and Drive nodes use. */
const GOOGLE_SIGN_IN = connectionOf({ id: 'g-1', type: 'google', name: 'Google', fields: { credentialMode: 'user' } });

/** The person's own Google API key, the mode a Gemini node takes. */
const GOOGLE_KEY = connectionOf({ id: 'g-2', type: 'google', name: 'Google API key', fields: { credentialMode: 'apiKey' } });

/** The model setting of a service whose connection narrows it. */
const MODEL_PROPERTY = { name: 'model', type: 'string', title: 'Model', path: 'model', default: 'sonnet', enum: [['sonnet', 'Sonnet'], ['haiku', 'Haiku']] };

/** A service whose connection narrows its model, with its full definition. */
const SCOPED = credentialsOf({ title: 'Anthropic', credentials: { type: 'anthropic', label: 'Anthropic', scopes: [{ field: 'model' }] }, properties: [MODEL_PROPERTY] });

// =============================================================================
// Tests
// =============================================================================

describe('credentialsOf and connectionNameOf', () => {
	it('reads the credentials block and the name a node gives', () => {
		assert.deepEqual(credentialsOf({ credentials: { type: 'anthropic' } }), { credentials: { type: 'anthropic' } });
		assert.deepEqual(credentialsOf({ title: 'Webhook' }), {});
		assert.equal(credentialsOf(undefined), undefined);
		assert.equal(connectionNameOf({ connection: 'Claude' }), 'Claude');
		assert.equal(connectionNameOf({ connection: '  ' }), undefined);
		assert.equal(connectionNameOf({ connection: 7 }), undefined);
	});

	it('keeps the service’s properties beside its block, so the shell can read a setting’s path and default', () => {
		assert.deepEqual(credentialsOf({ credentials: { type: 'anthropic' }, properties: [MODEL_PROPERTY] }), { credentials: { type: 'anthropic' }, properties: [MODEL_PROPERTY] });
	});
});

describe('what the connection allows', () => {
	it('the one check reports a value the connection does not allow, as the shell judges it', () => {
		const narrow = connectionOf({ id: 'c-1', name: 'Claude', scopes: { model: ['haiku'] } });
		const problem = nodeConnectionProblem(SCOPED, { connection: 'Claude', model: 'sonnet' }, [narrow]);
		assert.equal(problem?.reason, 'not_allowed');
		assert.equal(problem?.connection, narrow);
		assert.equal(nodeConnectionProblem(SCOPED, { connection: 'Claude', model: 'haiku' }, [narrow]), null);
	});

	it('the connections compared for the server’s word read what each allows as a map', () => {
		const one = [connectionOf({ id: 'c-1', name: 'Claude', scopes: { model: ['haiku'] } })];
		const all = [connectionOf({ id: 'c-1', name: 'Claude', scopes: { model: '*' } })];
		assert.doesNotThrow(() => connectionsBasis(one, ANTHROPIC_TYPE));
		assert.notEqual(connectionsBasis(one, ANTHROPIC_TYPE), connectionsBasis(all, ANTHROPIC_TYPE));
	});

	it('the form’s allowed values come from the connection the node’s name finds (new)', () => {
		const narrow = connectionOf({ id: 'c-1', name: 'Claude', scopes: { model: ['haiku'] } });
		assert.deepEqual(allowedFor(SCOPED, { connection: 'claude' }, [narrow]), { model: { entry: ['haiku'], connection: 'Claude' } });
		assert.equal(allowedFor(SCOPED, { connection: 'Other' }, [narrow]), undefined);
		assert.equal(allowedFor(SCOPED, { connection: 'Claude' }, null), undefined);
	});

	it('a connection named in a node moves only its untouched defaults', () => {
		const narrow = connectionOf({ id: 'c-1', name: 'Claude', scopes: { model: ['haiku'] } });
		assert.deepEqual(withConnectionDefaults(SCOPED, { connection: 'Claude' }, [narrow]), { connection: 'Claude', model: 'haiku' });
		// A value the person chose stays, and shows as not allowed
		assert.deepEqual(withConnectionDefaults(SCOPED, { connection: 'Claude', model: 'sonnet' }, [narrow]), { connection: 'Claude', model: 'sonnet' });
		assert.deepEqual(withConnectionDefaults(SCOPED, { connection: 'Claude' }, null), { connection: 'Claude' });
	});
});

describe('nodeConnectionProblem: the one check', () => {
	it('finds nothing wrong with a node whose name finds an active connection', () => {
		assert.equal(nodeConnectionProblem(LLM, { connection: 'claude' }, ALL), null);
	});

	it('finds nothing for a node that takes no connection', () => {
		assert.equal(nodeConnectionProblem(credentialsOf({ title: 'Webhook' }), {}, ALL), null);
	});

	it('reports nothing before the connections are known', () => {
		assert.equal(nodeConnectionProblem(LLM, {}, null), null);
	});

	it('says a node names no connection', () => {
		assert.equal(nodeConnectionProblem(LLM, {}, ALL)?.reason, 'no_connection_name');
	});

	it('says a name finds nothing', () => {
		const problem = nodeConnectionProblem(LLM, { connection: 'orders-test' }, ALL);
		assert.equal(problem?.reason, 'name_not_found');
		assert.match(problem?.text ?? '', /orders-test/);
	});

	it('says the connection is disabled, or needs signing in again', () => {
		assert.equal(nodeConnectionProblem(LLM, { connection: 'Old' }, ALL)?.reason, 'connection_disabled');
		assert.equal(nodeConnectionProblem(LLM, { connection: 'Signed out' }, ALL)?.reason, 'sign_in_needed');
	});

	it("keeps the server's not_allowed and connection_mismatch while the name and the connections are unchanged", () => {
		for (const reason of ['not_allowed', 'connection_mismatch'] as const) {
			const entry = { node: 'llm_1', type: ANTHROPIC_TYPE, label: 'Anthropic', name: 'Claude', status: 'insufficient', reason, message: `Claude (yours) does not allow ${reason}` };
			const word = serverWordOf(entry, ALL);
			const problem = nodeConnectionProblem(LLM, { connection: 'Claude' }, ALL, word);
			assert.equal(problem?.reason, reason);
			assert.equal(problem?.text, entry.message);
			assert.equal(problem?.connection?.id, 'c-1');
		}
	});

	it("keeps the server's no_keyring and unavailable on a refusal's entry", () => {
		for (const reason of ['no_keyring', 'unavailable'] as const) {
			const word = serverWordOf({ type: ANTHROPIC_TYPE, name: 'Claude', reason, text: `cannot: ${reason}` }, ALL);
			assert.equal(nodeConnectionProblem(LLM, { connection: 'Claude' }, ALL, word)?.reason, reason);
		}
	});

	it("drops the server's word once the node names another connection", () => {
		const word = serverWordOf({ type: ANTHROPIC_TYPE, name: 'Claude', status: 'insufficient', reason: 'not_allowed', message: 'no' }, ALL);
		assert.equal(nodeConnectionProblem(LLM, { connection: 'Team Claude' }, ALL, word), null);
		// The name compares without regard to case
		assert.equal(nodeConnectionProblem(LLM, { connection: 'CLAUDE' }, ALL, word)?.reason, 'not_allowed');
	});

	it("drops the server's word once a connection of the type changed (an edit widened it)", () => {
		const word = serverWordOf({ type: ANTHROPIC_TYPE, name: 'Claude', status: 'insufficient', reason: 'not_allowed', message: 'no' }, ALL);
		const widened = [{ ...MINE, scopes: { model: ['claude-opus-4-6'] } }, TEAMS, DISABLED, SIGNED_OUT] as typeof ALL;
		let problem: unknown = 'not read';
		assert.doesNotThrow(() => {
			problem = nodeConnectionProblem(LLM, { connection: 'Claude' }, widened, word);
		}, 'what a connection allows is a map by setting');
		assert.equal(problem, null);
	});

	it("keeps the server's word when only a connection of another type changed", () => {
		const word = serverWordOf({ type: ANTHROPIC_TYPE, name: 'Claude', status: 'insufficient', reason: 'not_allowed', message: 'no' }, ALL);
		const other = [...ALL, connectionOf({ id: 'p-1', type: 'postgres', name: 'Sales DB' })];
		assert.equal(nodeConnectionProblem(LLM, { connection: 'Claude' }, other, word)?.reason, 'not_allowed');
	});

	it("speaks before the server's word: the client's own check is first", () => {
		const word = serverWordOf({ type: ANTHROPIC_TYPE, name: null, status: 'insufficient', reason: 'not_allowed', message: 'no' }, ALL);
		assert.equal(nodeConnectionProblem(LLM, {}, ALL, word)?.reason, 'no_connection_name');
	});
});

describe('serverWordOf and credentialEntryOf', () => {
	it('keeps no word for a bound or unchecked validation entry', () => {
		assert.equal(serverWordOf({ type: ANTHROPIC_TYPE, name: 'Claude', status: 'bound' }, ALL), undefined);
		assert.equal(serverWordOf({ type: ANTHROPIC_TYPE, name: 'Claude', status: 'unchecked', reason: 'no_keyring' }, ALL), undefined);
		assert.equal(serverWordOf(undefined, ALL), undefined);
	});

	it("keeps an unbound entry's reason and message, against the type's connections", () => {
		const word = serverWordOf({ type: ANTHROPIC_TYPE, name: 'X', status: 'unbound', reason: 'name_not_found', message: 'no Anthropic connection called "X" is available to you' }, ALL);
		assert.deepEqual(word, { reason: 'name_not_found', text: 'no Anthropic connection called "X" is available to you', name: 'X', basis: connectionsBasis(ALL, ANTHROPIC_TYPE) });
	});

	it("finds the node's entry in a validate reply", () => {
		const entry = { node: 'llm_1', type: ANTHROPIC_TYPE, label: 'Anthropic', name: null, status: 'unbound', reason: 'no_connection_name', message: 'has no connection yet: pick one in its settings, or add one' };
		assert.deepEqual(credentialEntryOf({ errors: [], warnings: [], credentials: [{ node: 'other' }, entry] }, 'llm_1'), entry);
		assert.equal(credentialEntryOf({ errors: [] }, 'llm_1'), undefined);
		assert.equal(credentialEntryOf(null, 'llm_1'), undefined);
	});
});

describe('gearOf', () => {
	it('is grey for a healthy node, with no title', () => {
		assert.deepEqual(gearOf(true, null), { red: false });
		assert.deepEqual(gearOf(undefined, null), { red: false });
	});

	it('is red for settings that are not valid', () => {
		assert.deepEqual(gearOf(false, null), { red: true });
	});

	it("is red for every connection reason, its sentence the gear's title", () => {
		for (const reason of ['no_connection_name', 'name_not_found', 'connection_disabled', 'sign_in_needed', 'not_allowed', 'connection_mismatch', 'no_keyring', 'unavailable'] as const) {
			assert.deepEqual(gearOf(true, { reason, text: `the reason is ${reason}` }), { red: true, title: `The reason is ${reason}.` });
		}
	});

	it('words a sentence once', () => {
		assert.equal(sentenceOf('Sales DB (yours) is disabled.'), 'Sales DB (yours) is disabled.');
		assert.equal(sentenceOf('names no connection'), 'Names no connection.');
	});
});

describe('connectionActionOf', () => {
	it('adds a connection for a node that names none', () => {
		assert.deepEqual(connectionActionOf({ reason: 'no_connection_name' }, 'anthropic', undefined), { label: ADD_CONNECTION, request: { mode: 'add', type: 'anthropic' } });
	});

	it('offers to add the missing name', () => {
		assert.deepEqual(connectionActionOf({ reason: 'name_not_found' }, 'mysql', 'orders-test'), { label: ADD_CONNECTION, request: { mode: 'add', type: 'mysql', name: 'orders-test' } });
	});

	it("edits the person's own connection and views anyone else's", () => {
		for (const reason of ['connection_disabled', 'sign_in_needed', 'not_allowed', 'connection_mismatch']) {
			assert.deepEqual(connectionActionOf({ reason, connection: MINE }, 'anthropic', 'Claude'), { label: EDIT_CONNECTION, request: { mode: 'edit', connectionId: 'c-1' } });
			assert.deepEqual(connectionActionOf({ reason, connection: TEAMS }, 'anthropic', 'Team Claude'), { label: VIEW_CONNECTION, request: { mode: 'view', connectionId: 'c-2' } });
		}
	});

	it("names the node's service in every request, so the connection screen opens on that node's choices", () => {
		const service = 'rocketride.llm_anthropic';
		assert.deepEqual(connectionActionOf({ reason: 'no_connection_name' }, 'anthropic', undefined, service)?.request, { mode: 'add', type: 'anthropic', service });
		assert.deepEqual(connectionActionOf({ reason: 'name_not_found' }, 'anthropic', 'Mine', service)?.request, { mode: 'add', type: 'anthropic', name: 'Mine', service });
		assert.deepEqual(connectionActionOf({ reason: 'not_allowed', connection: MINE }, 'anthropic', 'Claude', service)?.request, { mode: 'edit', connectionId: 'c-1', service });
		assert.deepEqual(connectionActionOf({ reason: 'not_allowed', connection: TEAMS }, 'anthropic', 'Team Claude', service)?.request, { mode: 'view', connectionId: 'c-2', service });
	});

	it('names the credential modes the node takes in an add, so the connection screen offers only those', () => {
		const service = 'rocketride.llm_gemini';
		assert.deepEqual(connectionActionOf({ reason: 'no_connection_name' }, 'google', undefined, service, ['apiKey'])?.request, { mode: 'add', type: 'google', credentialModes: ['apiKey'], service });
		assert.deepEqual(connectionActionOf({ reason: 'name_not_found' }, 'google', 'Gemini', service, ['apiKey'])?.request, { mode: 'add', type: 'google', name: 'Gemini', credentialModes: ['apiKey'], service });
		// An edit or a view opens the connection as it is; no modes, none named
		assert.deepEqual(connectionActionOf({ reason: 'connection_mismatch', connection: GOOGLE_KEY }, 'google', 'Google API key', service, ['apiKey'])?.request, { mode: 'edit', connectionId: 'g-2', service });
		assert.deepEqual(connectionActionOf({ reason: 'no_connection_name' }, 'google', undefined, service, [])?.request, { mode: 'add', type: 'google', service });
	});

	it('adds one in a mode the node takes, never edits or views, when the connection the name finds is in another mode (the other nodes that use it keep it)', () => {
		const service = 'rocketride.llm_gemini';
		const add = { label: ADD_CONNECTION, request: { mode: 'add', type: 'google', credentialModes: ['apiKey'], service } };
		// The person's own sign-in and the team's: neither is changed, nor overridden under its name
		assert.deepEqual(connectionActionOf({ reason: 'connection_mismatch', connection: GOOGLE_SIGN_IN }, 'google', 'Google', service, ['apiKey']), add);
		assert.deepEqual(connectionActionOf({ reason: 'connection_mismatch', connection: connectionOf({ id: 'g-3', type: 'google', name: 'Google', canEdit: false, level: 'team', fields: { credentialMode: 'user' } }) }, 'google', 'Google', service, ['apiKey']), add);
		// Turned off or signed out as well: turning it on or signing in still leaves a mode the node does not take
		assert.deepEqual(connectionActionOf({ reason: 'connection_disabled', connection: { ...GOOGLE_SIGN_IN, status: 'disabled' } }, 'google', 'Google', service, ['apiKey']), add);
		assert.deepEqual(connectionActionOf({ reason: 'sign_in_needed', connection: { ...GOOGLE_SIGN_IN, status: 'auth_required' } }, 'google', 'Google', service, ['apiKey']), add);
		// A node that takes every mode, or another account in a mode it takes: the connection's own screen, as before
		assert.deepEqual(connectionActionOf({ reason: 'connection_disabled', connection: GOOGLE_SIGN_IN }, 'google', 'Google', service)?.label, EDIT_CONNECTION);
		assert.deepEqual(connectionActionOf({ reason: 'connection_mismatch', connection: GOOGLE_KEY }, 'google', 'Google API key', service, ['apiKey'])?.label, EDIT_CONNECTION);
	});

	it("a node's Save that the server refuses for a connection in another mode offers the add, with the node's modes", () => {
		const gemini = credentialsOf({ title: 'Gemini', credentials: { type: 'google', label: 'Google', credentialModes: ['apiKey'] } });
		const response = { errors: [], credentials: [{ node: 'gemini_1', type: 'google', name: 'Google', status: 'insufficient', reason: 'connection_mismatch', message: 'Google (yours) is not in a credential mode this node takes (apiKey)' }] };
		const verdict = nodeSaveVerdictOf(response, 'gemini_1', gemini, { connection: 'Google' }, [GOOGLE_SIGN_IN, GOOGLE_KEY], 'rocketride.llm_gemini');
		assert.deepEqual(verdict, {
			kind: 'connection',
			text: 'Google (yours) is not in a credential mode this node takes (apiKey).',
			action: { label: ADD_CONNECTION, request: { mode: 'add', type: 'google', credentialModes: ['apiKey'], service: 'rocketride.llm_gemini' } },
			word: serverWordOf(response.credentials[0], [GOOGLE_SIGN_IN, GOOGLE_KEY]),
		});
	});

	it('offers nothing when no connection screen can help', () => {
		assert.equal(connectionActionOf({ reason: 'no_keyring' }, 'anthropic', 'Claude'), null);
		assert.equal(connectionActionOf({ reason: 'unavailable' }, 'anthropic', 'Claude'), null);
	});
});

describe('the name a node takes', () => {
	it('takes the name of a connection the pane added or overrode from it, never of an edit', () => {
		assert.equal(nameAfterPaneSave({ mode: 'add', type: 'anthropic' }, MINE), 'Claude');
		assert.equal(nameAfterPaneSave({ mode: 'override', connectionId: 'c-2' }, MINE), 'Claude');
		assert.equal(nameAfterPaneSave({ mode: 'edit', connectionId: 'c-1' }, MINE), undefined);
		assert.equal(nameAfterPaneSave({ mode: 'view', connectionId: 'c-2' }, MINE), undefined);
	});

	it('sets and removes the name in a config', () => {
		assert.deepEqual(withConnectionName({ model: 'x' }, 'Claude'), { model: 'x', connection: 'Claude' });
		assert.deepEqual(withConnectionName({ model: 'x', connection: 'Claude' }, undefined), { model: 'x' });
	});

	it('gives a dropped node the initial name for its type', () => {
		const types = [{ type: ANTHROPIC_TYPE, label: 'Anthropic', standardName: 'Anthropic' }];
		const standard = connectionOf({ id: 'c-9', name: 'Anthropic' });
		assert.deepEqual(withInitialConnection(LLM, { mode: 'Pipe' }, types, [standard, MINE]), { mode: 'Pipe', connection: 'Anthropic' });
		// The only connection of the type, when none has the standard name
		assert.deepEqual(withInitialConnection(LLM, {}, types, [MINE]), { connection: 'Claude' });
	});

	it('moves a dropped node’s untouched default into what the connection it names allows', () => {
		const types = [{ type: ANTHROPIC_TYPE, label: 'Anthropic', standardName: 'Claude' }];
		const narrow = connectionOf({ id: 'c-1', name: 'Claude', scopes: { model: ['haiku'] } });
		assert.deepEqual(withInitialConnection(SCOPED, {}, types, [narrow]), { connection: 'Claude', model: 'haiku' });
		// A connection that allows the declared default leaves it unwritten
		assert.deepEqual(withInitialConnection(SCOPED, {}, types, [{ ...narrow, scopes: { model: '*' } }]), { connection: 'Claude' });
	});

	it('leaves a node alone that names one, takes none, or has nothing to start with', () => {
		const types = [{ type: ANTHROPIC_TYPE, label: 'Anthropic', standardName: 'Anthropic' }];
		assert.deepEqual(withInitialConnection(LLM, { connection: 'Mine' }, types, [MINE]), { connection: 'Mine' });
		assert.deepEqual(withInitialConnection(credentialsOf({}), {}, types, [MINE]), {});
		assert.deepEqual(withInitialConnection(LLM, {}, types, [MINE, TEAMS]), {});
		assert.deepEqual(withInitialConnection(LLM, {}, types, null), {});
	});
});

describe('nodeSaveVerdictOf: what a Save of one node shows', () => {
	/** A validate reply naming one node's connection entry. */
	const reply = (entry: Record<string, unknown>, extra: Record<string, unknown> = {}) => ({ errors: [], warnings: [], credentials: [{ node: 'llm_1', type: 'anthropic', label: 'Anthropic', ...entry }], ...extra });

	it("the server's not-allowed entry: its bare sentence and Edit connection for the person's own", () => {
		const verdict = nodeSaveVerdictOf(reply({ name: 'Claude', status: 'insufficient', reason: 'not_allowed', message: 'Claude (yours) does not allow model claude-opus-4-6' }), 'llm_1', LLM, { connection: 'Claude' }, ALL);
		assert.equal(verdict.kind, 'connection');
		assert.deepEqual(verdict.kind === 'connection' ? [verdict.text, verdict.action] : null, ['Claude (yours) does not allow model claude-opus-4-6.', { label: EDIT_CONNECTION, request: { mode: 'edit', connectionId: 'c-1' } }]);
	});

	it("its action's request names the node's service, so the connection screen opens on that node's choices", () => {
		const verdict = nodeSaveVerdictOf(reply({ name: 'Claude', status: 'insufficient', reason: 'not_allowed', message: 'Claude (yours) does not allow model x' }), 'llm_1', LLM, { connection: 'Claude' }, ALL, 'rocketride.llm_anthropic');
		assert.deepEqual(verdict.kind === 'connection' ? verdict.action?.request : null, { mode: 'edit', connectionId: 'c-1', service: 'rocketride.llm_anthropic' });
	});

	it('one the person may not change: View connection', () => {
		const verdict = nodeSaveVerdictOf(reply({ name: 'Team Claude', status: 'insufficient', reason: 'not_allowed', message: 'Team Claude (Development) does not allow model x' }), 'llm_1', LLM, { connection: 'Team Claude' }, ALL);
		assert.deepEqual(verdict.kind === 'connection' ? verdict.action : null, { label: VIEW_CONNECTION, request: { mode: 'view', connectionId: 'c-2' } });
	});

	it('a name that finds nothing: Add connection…, the name offered', () => {
		const verdict = nodeSaveVerdictOf(reply({ name: 'Nowhere', status: 'unbound', reason: 'name_not_found', message: 'no Anthropic connection called "Nowhere" is available to you' }), 'llm_1', LLM, { connection: 'Nowhere' }, ALL);
		assert.deepEqual(verdict.kind === 'connection' ? verdict.action : null, { label: ADD_CONNECTION, request: { mode: 'add', type: 'anthropic', name: 'Nowhere' } });
	});

	it('the client check speaks first: a stored value the connection does not allow, with no reply at all', () => {
		const narrow = connectionOf({ id: 'c-5', name: 'Narrow', scopes: { model: ['haiku'] } });
		const verdict = nodeSaveVerdictOf(undefined, 'llm_1', SCOPED, { connection: 'Narrow', model: 'sonnet' }, [narrow]);
		assert.deepEqual(verdict.kind === 'connection' ? [verdict.text, verdict.action?.label] : verdict, ['Narrow (yours) does not allow model sonnet.', EDIT_CONNECTION]);
	});

	it('a raised refusal read as entries draws the same (validationRefusal)', () => {
		const refused = { errors: [], warnings: [], credentials: [{ node: 'llm_1', type: 'anthropic', label: 'Anthropic', name: 'Claude', status: 'insufficient', reason: 'not_allowed', message: 'Claude (yours) does not allow model x', connection: { id: 'c-1', name: 'Claude' } }] };
		assert.equal(nodeSaveVerdictOf(refused, 'llm_1', LLM, { connection: 'Claude' }, ALL).kind, 'connection');
	});

	it('reads the entry under a reply\'s data too (the SQL app\'s validate)', () => {
		const verdict = nodeSaveVerdictOf({ data: reply({ name: 'Claude', status: 'insufficient', reason: 'not_allowed', message: 'Claude (yours) does not allow database x' }) }, 'llm_1', LLM, { connection: 'Claude' }, ALL);
		assert.deepEqual(verdict.kind === 'connection' ? [verdict.text, verdict.action] : verdict, ['Claude (yours) does not allow database x.', { label: EDIT_CONNECTION, request: { mode: 'edit', connectionId: 'c-1' } }]);
	});

	it("the server's error of the same node, in the same sentence, is never shown beside the entry", () => {
		const sentence = 'Claude (yours) does not allow model claude-opus-4-6';
		const verdict = nodeSaveVerdictOf(reply({ name: 'Claude', status: 'insufficient', reason: 'not_allowed', message: sentence }, { errors: [{ id: 'llm_1', message: sentence }] }), 'llm_1', LLM, { connection: 'Claude' }, ALL);
		assert.deepEqual(verdict.kind === 'connection' ? verdict.text : verdict, `${sentence}.`);
	});

	it('an entry that says the node cannot run, with no reason the check reads, still speaks with its sentence', () => {
		const verdict = nodeSaveVerdictOf(reply({ name: 'Claude', status: 'unbound', message: 'Claude (yours) cannot serve this node', connection: { id: 'c-1', name: 'Claude' } }, { errors: [{ id: 'llm_1', message: 'Claude (yours) cannot serve this node' }] }), 'llm_1', LLM, { connection: 'Claude' }, ALL);
		assert.deepEqual(verdict.kind === 'connection' ? [verdict.text, verdict.action?.label] : verdict, ['Claude (yours) cannot serve this node.', EDIT_CONNECTION]);
	});

	it('before the connections are known the server entry speaks alone', () => {
		const verdict = nodeSaveVerdictOf(reply({ name: 'Claude', status: 'insufficient', reason: 'not_allowed', message: 'Claude (yours) does not allow model x', connection: { id: 'c-1', name: 'Claude' } }), 'llm_1', LLM, { connection: 'Claude' }, null);
		assert.deepEqual(verdict.kind === 'connection' ? [verdict.text, verdict.action?.label] : verdict, ['Claude (yours) does not allow model x.', VIEW_CONNECTION]);
	});

	it('errors when the connection serves the node; nothing for warnings alone', () => {
		assert.deepEqual(nodeSaveVerdictOf(reply({ name: 'Claude', status: 'bound' }, { errors: [{ message: 'no answer route' }] }), 'llm_1', LLM, { connection: 'Claude' }, ALL), { kind: 'errors', text: 'Validation error: no answer route' });
		assert.deepEqual(nodeSaveVerdictOf(reply({ name: 'Claude', status: 'bound' }, { warnings: [{ id: 'llm_1', message: 'Model: "Claude Opus 4.1" is deprecated' }] }), 'llm_1', LLM, { connection: 'Claude' }, ALL), { kind: 'saved' });
	});
});

describe('standingRefusal: a refusal the check could not word', () => {
	const refusal = { text: 'The connection is inactive.', action: null };

	it('stands while the connections are the ones the Save saw', () => {
		assert.equal(standingRefusal({ refusal, seen: null }, null), refusal);
		assert.equal(standingRefusal({ refusal, seen: ALL }, ALL), refusal);
	});

	it('goes when the connections change: loaded, or one edited', () => {
		assert.equal(standingRefusal({ refusal, seen: null }, ALL), null);
		assert.equal(standingRefusal({ refusal, seen: ALL }, [...ALL]), null);
	});

	it('nothing when the Save kept no refusal', () => {
		assert.equal(standingRefusal({ seen: ALL }, ALL), null);
		assert.equal(standingRefusal(null, ALL), null);
	});
});
