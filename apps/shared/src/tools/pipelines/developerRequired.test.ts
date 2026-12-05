// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * An organization with no developer id: what is known of it, when the
 * gate shuts, and the refusal a run without one is told apart by.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { developerGateOf, developerStateOf, isDeveloperRequiredRefusal, lacksDeveloperId, noteRegistered } from './developerRequired';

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
	assert.equal(isDeveloperRequiredRefusal({ code: 'TASK_ENV_CHANGED', requires: 'developerId' }), false);
	assert.equal(isDeveloperRequiredRefusal('developerId'), false);
	assert.equal(isDeveloperRequiredRefusal(null), false);
});

// ── developerGateOf: the gate shuts only on SaaS, for an id known to be none ──

test('developerGateOf: an OSS server with an empty id is not blocked (it has no developer ids to set)', () => {
	assert.equal(developerGateOf({ capabilities: [], organization: { id: 'org-oss', developerId: '', permissions: ['org.admin'] } }).blocked, false);
	assert.equal(developerGateOf({ organization: { id: 'org-oss', developerId: '', permissions: ['org.admin'] } }).blocked, false);
});

test('developerGateOf: SaaS with an empty id is blocked; an admin may register, a member may not', () => {
	const admin = developerGateOf({ capabilities: ['saas'], organization: { id: 'org-gate-admin', name: 'Acme Labs', developerId: '', permissions: ['org.admin'] } });
	assert.deepEqual(admin, { blocked: true, canRegister: true, organizationId: 'org-gate-admin', organizationName: 'Acme Labs' });
	const member = developerGateOf({ capabilities: ['saas'], organization: { id: 'org-gate-member', developerId: null, permissions: ['task.run'] } });
	assert.deepEqual(member, { blocked: true, canRegister: false, organizationId: 'org-gate-member' });
});

test('developerGateOf: SaaS with an id set is not blocked', () => {
	assert.equal(developerGateOf({ capabilities: ['saas'], organization: { id: 'org-gate-set', developerId: 'acme', permissions: [] } }).blocked, false);
});

test('developerGateOf: an id the host cannot tell never blocks (the key absent, no organization, no account)', () => {
	assert.equal(developerGateOf({ capabilities: ['saas'], organization: { id: 'org-gate-unknown', permissions: ['org.admin'] } }).blocked, false);
	assert.equal(developerGateOf({ capabilities: ['saas'] }).blocked, false);
	assert.deepEqual(developerGateOf(undefined), { blocked: false, canRegister: undefined });
});

test('developerGateOf: an id registered here opens the gate before the account push names it', () => {
	const stale = { capabilities: ['saas'], organization: { id: 'org-gate-registered', developerId: '', permissions: ['org.admin'] } };
	assert.equal(developerGateOf(stale).blocked, true);
	noteRegistered(stale.organization.id, 'acme_labs');
	assert.equal(developerGateOf(stale).blocked, false);
});
