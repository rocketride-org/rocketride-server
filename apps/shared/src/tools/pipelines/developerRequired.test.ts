// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * An organization with no developer id: what is known of it, what the
 * gate shows (pass, loading, blocked), where the account is read from, and
 * the refusal a run without one is told apart by.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { claimSteps, currentAccountOf, developerGateOf, developerStateOf, isDeveloperRequiredRefusal, isValidDeveloperId, lacksDeveloperId, noteRegistered, PUBLIC_NAME_MAX, publicNameDefault, publicNameProblem } from './developerRequired';
import type { IPlayAccount } from './developerRequired';

test('noteRegistered: an id just registered is the organization\'s before the account push arrives, and only that organization\'s', () => {
	const stale = { organization: { id: 'org-registered', developerId: '', permissions: ['org.admin'] } };
	assert.equal(developerStateOf(stale).developerId, '');
	noteRegistered(stale.organization.id, 'acme_labs');
	// The snapshot still says none: the registration answers for it
	assert.equal(developerStateOf(stale).developerId, 'acme_labs');
	// Another organization is not given it
	assert.equal(developerStateOf({ organization: { id: 'org-other', developerId: '', permissions: [] } }).developerId, '');
	// The push, when it comes, is what is read
	assert.equal(developerStateOf({ organization: { id: 'org-registered', developerId: 'acme_labs', permissions: [] } }).developerId, 'acme_labs');
});

test('noteRegistered: the server wins: a push naming a DIFFERENT id is read, and the memory is gone after it', () => {
	const stale = { organization: { id: 'org-server-wins', developerId: '', permissions: ['org.admin'] } };
	noteRegistered(stale.organization.id, 'what_was_typed');
	assert.equal(developerStateOf(stale).developerId, 'what_was_typed');
	// The push names another id: that one, never the remembered one
	assert.equal(developerStateOf({ organization: { id: 'org-server-wins', developerId: 'what_the_server_kept', permissions: [] } }).developerId, 'what_the_server_kept');
	// The memory went with that push: a later snapshot is read as it is
	assert.equal(developerStateOf(stale).developerId, '');
});

test('noteRegistered: an empty id, or no organization, is not remembered', () => {
	const stale = { organization: { id: 'org-empty-answer', developerId: '', permissions: ['org.admin'] } };
	noteRegistered(stale.organization.id, '');
	assert.equal(developerStateOf(stale).developerId, '');
	noteRegistered(undefined, 'nobody_s');
	noteRegistered(null, 'nobody_s');
	assert.equal(developerStateOf(stale).developerId, '');
});

test('developerStateOf: an organization that reports an empty id has NONE, and its admin may register; no organization is unknown', () => {
	assert.deepEqual(developerStateOf({ organization: { developerId: '', permissions: ['org.admin'] } }), { developerId: '', canRegister: true });
	assert.deepEqual(developerStateOf({ organization: { developerId: null, permissions: ['task.run'] } }), { developerId: '', canRegister: false });
	// A server that does not send the key says nothing: the server decides, never "none"
	assert.deepEqual(developerStateOf({ organization: { permissions: ['org.admin'] } }), { developerId: undefined, canRegister: true });
	assert.deepEqual(developerStateOf({ organization: { developerId: 'acme', permissions: [] } }), { developerId: 'acme', canRegister: false });
	assert.deepEqual(developerStateOf({}), { developerId: undefined, canRegister: undefined });
	assert.deepEqual(developerStateOf(undefined), { developerId: undefined, canRegister: undefined });
});

/** The server's refusal as the SDK throws it: its code and field on the exception, the whole packet kept beside them. */
const REFUSAL = Object.assign(new Error('Running a pipeline requires a registered developer id, and your organization has none.'), {
	code: 'TASK_INVALID_ARGUMENT',
	field: 'developerId',
	dapResult: { code: 'TASK_INVALID_ARGUMENT', field: 'developerId', requires: 'developerId' },
});

test('lacksDeveloperId: only a KNOWN empty id is none; an id the host cannot tell is left to the server', () => {
	assert.equal(lacksDeveloperId(''), true);
	assert.equal(lacksDeveloperId('acme'), false);
	assert.equal(lacksDeveloperId(undefined), false);
	assert.equal(lacksDeveloperId(null), false);
});

test('isDeveloperRequiredRefusal: the code and what the account requires decide, never the words', () => {
	assert.equal(isDeveloperRequiredRefusal(REFUSAL), true);
	assert.equal(isDeveloperRequiredRefusal({ code: 'TASK_INVALID_ARGUMENT', requires: 'developerId' }), true);
	// A MALFORMED developer segment is refused with the same code and field, by an organization that has an id: not this
	assert.equal(isDeveloperRequiredRefusal({ code: 'TASK_INVALID_ARGUMENT', field: 'developerId', dapResult: { field: 'developerId' } }), false);
	// The same words under another code, or the same code about another argument, are other refusals
	assert.equal(isDeveloperRequiredRefusal(new Error(REFUSAL.message)), false);
	assert.equal(isDeveloperRequiredRefusal({ code: 'TASK_INVALID_ARGUMENT', field: 'source' }), false);
	assert.equal(isDeveloperRequiredRefusal({ code: 'TASK_STOPPED', requires: 'developerId' }), false);
	assert.equal(isDeveloperRequiredRefusal('developerId'), false);
	assert.equal(isDeveloperRequiredRefusal(null), false);
});

// ── developerGateOf: pass, loading or blocked ───────────────────────────────

/** A SaaS account for the gate, with its organization. */
function saas(organization: IPlayAccount['organization']): IPlayAccount {
	return { capabilities: ['saas'], organization };
}

test('developerGateOf: not connected passes, whatever the account says (offline editing keeps working)', () => {
	assert.deepEqual(developerGateOf({ connected: false, statusKnown: true, account: saas({ id: 'org-offline', developerId: '', permissions: ['org.admin'] }) }), { state: 'pass', canRegister: undefined });
	assert.deepEqual(developerGateOf({ connected: false, statusKnown: true, account: undefined }), { state: 'pass', canRegister: undefined });
});

test('developerGateOf: a connection not heard from yet is loading, not offline (a VS Code webview before its first status delivery); known, offline still passes; a caller that does not say waits (R486)', () => {
	assert.deepEqual(developerGateOf({ connected: false, statusKnown: false, account: undefined }), { state: 'loading', canRegister: undefined });
	assert.deepEqual(developerGateOf({ connected: false, statusKnown: false, account: saas({ id: 'org-unheard', developerId: 'acme', permissions: [] }) }), { state: 'loading', canRegister: undefined });
	assert.deepEqual(developerGateOf({ connected: false, statusKnown: true, account: undefined }), { state: 'pass', canRegister: undefined });
	assert.deepEqual(developerGateOf({ connected: false, account: undefined }), { state: 'loading', canRegister: undefined }, 'a caller that does not say waits: absent is not known');
});

test('developerGateOf: connected with no account delivered yet is loading (no product UI before the account is known)', () => {
	assert.deepEqual(developerGateOf({ connected: true, statusKnown: true, account: undefined }), { state: 'loading', canRegister: undefined });
	assert.deepEqual(developerGateOf({ connected: true, statusKnown: true, account: null }), { state: 'loading', canRegister: undefined });
});

test('developerGateOf: OSS passes, even with an empty id (it has no developer ids to set)', () => {
	assert.equal(developerGateOf({ connected: true, statusKnown: true, account: { capabilities: ['oss'], organization: { id: 'local', developerId: '', permissions: ['org.admin'] } } }).state, 'pass');
	assert.equal(developerGateOf({ connected: true, statusKnown: true, account: { organization: { id: 'local', developerId: '', permissions: ['org.admin'] } } }).state, 'pass');
});

test('developerGateOf: SaaS with no organization passes (nothing to register for, no admin to name; the server refuses its runs)', () => {
	assert.deepEqual(developerGateOf({ connected: true, statusKnown: true, account: saas(null) }), { state: 'pass', canRegister: undefined });
	assert.deepEqual(developerGateOf({ connected: true, statusKnown: true, account: { capabilities: ['saas'] } }), { state: 'pass', canRegister: undefined });
});

test('developerGateOf: SaaS with an id set passes', () => {
	assert.equal(developerGateOf({ connected: true, statusKnown: true, account: saas({ id: 'org-gate-set', developerId: 'acme', permissions: [] }) }).state, 'pass');
});

test('developerGateOf: SaaS with an empty id is blocked; an admin may register, a member may not', () => {
	const admin = developerGateOf({ connected: true, statusKnown: true, account: saas({ id: 'org-gate-admin', name: 'Acme Labs', developerId: '', permissions: ['org.admin'] }) });
	assert.deepEqual(admin, { state: 'blocked', canRegister: true, organizationId: 'org-gate-admin', organizationName: 'Acme Labs' });
	const member = developerGateOf({ connected: true, statusKnown: true, account: saas({ id: 'org-gate-member', developerId: null, permissions: ['task.run'] }) });
	assert.deepEqual(member, { state: 'blocked', canRegister: false, organizationId: 'org-gate-member' });
});

test('developerGateOf: SaaS with the key absent waits on developer_status, then an id passes and none is the gate', () => {
	const absent = saas({ id: 'org-gate-absent', permissions: ['org.admin'] });
	assert.deepEqual(developerGateOf({ connected: true, statusKnown: true, account: absent }), { state: 'loading', canRegister: true, organizationId: 'org-gate-absent', awaitingStatusOf: 'org-gate-absent' });
	assert.equal(developerGateOf({ connected: true, statusKnown: true, account: absent, statusAnswer: 'acme' }).state, 'pass');
	// None, or a lookup that failed (the watch files it as ''): the gate, and the server decides at Register
	assert.deepEqual(developerGateOf({ connected: true, statusKnown: true, account: absent, statusAnswer: '' }), { state: 'blocked', canRegister: true, organizationId: 'org-gate-absent' });
});

test('developerGateOf: an id registered here opens the gate before the account push names it', () => {
	const stale = saas({ id: 'org-gate-registered', developerId: '', permissions: ['org.admin'] });
	assert.equal(developerGateOf({ connected: true, statusKnown: true, account: stale }).state, 'blocked');
	noteRegistered('org-gate-registered', 'acme_labs');
	assert.equal(developerGateOf({ connected: true, statusKnown: true, account: stale }).state, 'pass');
});

test('developerGateOf: an id registered here opens the gate when the account omits the key, whatever developer_status said', () => {
	const absent = saas({ id: 'org-gate-absent-registered', permissions: ['org.admin'] });
	assert.equal(developerGateOf({ connected: true, statusKnown: true, account: absent, statusAnswer: '' }).state, 'blocked');
	noteRegistered('org-gate-absent-registered', 'acme_labs');
	assert.equal(developerGateOf({ connected: true, statusKnown: true, account: absent, statusAnswer: '' }).state, 'pass');
});

// ── currentAccountOf: the client's account first (it carries the pushes) ─────

test("currentAccountOf: the client's account wins over the manager's connect-time snapshot", () => {
	const pushed = { organization: { developerId: 'acme' } };
	const snapshot = { organization: { developerId: '' } };
	assert.equal(currentAccountOf({ getClient: () => ({ getAccountInfo: () => pushed }), getAccountInfo: () => snapshot }), pushed);
});

test("currentAccountOf: the manager's snapshot answers while there is no client, or the client holds none", () => {
	const snapshot = { organization: { developerId: '' } };
	assert.equal(currentAccountOf({ getClient: () => null, getAccountInfo: () => snapshot }), snapshot);
	assert.equal(currentAccountOf({ getClient: () => ({ getAccountInfo: () => undefined }), getAccountInfo: () => snapshot }), snapshot);
	assert.equal(currentAccountOf({ getClient: () => null, getAccountInfo: () => undefined }), undefined);
});

// ── isValidDeveloperId: the gate's client-side shape check ───────────────────

test('isValidDeveloperId: lowercase letters and underscores, starting with a letter', () => {
	for (const ok of ['acme', 'acme_labs', 'a']) assert.equal(isValidDeveloperId(ok), true, ok);
	for (const bad of ['Acme', '_acme', 'acme-labs', 'acme1', '', 'ac me']) assert.equal(isValidDeveloperId(bad), false, bad);
});

test('publicNameProblem: a public name is required, at most 48 characters, and not a default workspace name', () => {
	assert.equal(publicNameProblem(''), 'Enter a public name.');
	assert.equal(publicNameProblem('   '), 'Enter a public name.');
	assert.equal(publicNameProblem('a'.repeat(PUBLIC_NAME_MAX + 1)), 'Use 48 characters or fewer.');
	assert.equal(publicNameProblem('a'.repeat(PUBLIC_NAME_MAX)), '');
	assert.equal(publicNameProblem("Jordan's Workspace"), 'Use your own name or your studio\u2019s.');
	assert.equal(publicNameProblem('Jordan\u2019s workspace'), 'Use your own name or your studio\u2019s.');
	assert.equal(publicNameProblem('My Workspace'), 'Use your own name or your studio\u2019s.');
	assert.equal(publicNameProblem('Acme Labs'), '');
});

test('publicNameDefault: the workspace name unless it is a default one, then the person, else empty', () => {
	assert.equal(publicNameDefault('Acme Labs', 'Jordan Lee'), 'Acme Labs');
	assert.equal(publicNameDefault("Jordan's Workspace", 'Jordan Lee'), 'Jordan Lee');
	assert.equal(publicNameDefault(undefined, undefined), '');
});

test('claimSteps: the workspace is renamed before the claim only when the public name differs', () => {
	assert.deepEqual(claimSteps('Acme Labs', "Jordan's Workspace"), ['rename', 'claim']);
	assert.deepEqual(claimSteps(' Acme Labs ', 'Acme Labs'), ['claim']);
	assert.deepEqual(claimSteps('Acme Labs', undefined), ['rename', 'claim']);
});
