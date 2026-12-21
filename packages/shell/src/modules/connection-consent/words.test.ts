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
 * node:test suite for the consent screens' words and decisions (words.ts):
 * the dialog's title, lines and buttons for views A to E, "Trust" hidden when
 * a node that is not a platform node is involved, the mix of answerable and
 * not, the exact calls each button makes, what follows each answer, the
 * panel's three groups, who may revoke, the waiting count and the revoke
 * confirmation. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { ConsentListing, ConsentQuestion, ConsentRecord, ConsentUse } from 'rocketride';

import type { IAgentConnectionsContext, IConnection } from '../agent-connections/api';
import { consentCallsOf, consentGroupsOf, consentOutcomeOf, consentSettingWords, consentViewOf, mayRevoke, NODE_KEY_NOTE, ownConnectionCallOf, revokeConfirmOf, waitingConsentLine, waitingCountOf, waitingWordsOf } from './words';
import type { ConsentAsk, IConsentReader } from './words';

// =============================================================================
// FIXTURES
// =============================================================================

/** A member of Northwind whose home team is Development. */
const MEMBER: IAgentConnectionsContext = {
	user: { id: 'u-1', name: 'Rod' },
	homeTeam: { id: 't-dev', name: 'Development' },
	teamsAdministered: [],
	workspace: { id: 'org-me', name: 'Northwind' },
	workspaceAdmin: false,
};

/** The same person as a workspace admin (every team administered). */
const ADMIN: IAgentConnectionsContext = { ...MEMBER, teamsAdministered: [{ id: 't-dev', name: 'Development' }], workspaceAdmin: true };

/** The workspace's Sales DB, as the person's list shows it. */
const SALES_ORG: IConnection = { id: 'c-9', type: 'mysql', name: 'Sales DB', level: { kind: 'org' }, ownerName: 'Northwind', status: 'active', fields: {}, scopes: {}, canEdit: false, used: true };

const READER: IConsentReader = { context: MEMBER, connections: [SALES_ORG] };
const ADMIN_READER: IConsentReader = { context: ADMIN, connections: [SALES_ORG] };

const OUTSIDE = { kind: 'pipeline' as const, publisherOrgId: 'org-acme', publisher: 'acme', name: 'acme.steak', version: 4 };
const INSIDE = { kind: 'pipeline' as const, publisherOrgId: 'org-me', publisher: 'sam', name: 'sam.invoices', version: 2 };

/** The person's own Sales DB. */
const DB_MINE: ConsentUse = { node: 'db_1', title: 'Read orders', provider: 'db_mysql', type: 'mysql', label: 'MySQL', name: 'Sales DB', level: 'user', connectionId: 'c-1', settings: { database: 'sales' }, platformNode: true, answerable: true, granted: false };
/** The person's own Claude. */
const LLM_MINE: ConsentUse = { node: 'llm_1', title: 'Answer', provider: 'llm_anthropic', type: 'anthropic', label: 'Anthropic', name: 'Claude', level: 'user', connectionId: 'c-2', settings: { model: 'claude-sonnet-4-6' }, platformNode: true, answerable: true, granted: false };
/** The workspace's Sales DB, which only a workspace admin may allow. */
const DB_ORG: ConsentUse = { ...DB_MINE, level: 'org', connectionId: 'c-9', answerable: false };
/** A team's connection the person cannot see in their list. */
const DB_TEAM: ConsentUse = { ...DB_MINE, name: 'Corp MySQL', level: 'team', connectionId: 'c-5', answerable: false };
/** The person's Claude handed to a node that is not a platform node. */
const LLM_CUSTOM: ConsentUse = { ...LLM_MINE, node: 'fast_1', title: 'Fast answer', provider: 'acme.fast_llm', settings: {}, platformNode: false };

/**
 * A question.
 *
 * @param subject - What it is about.
 * @param uses - Its uses.
 * @returns The ask.
 */
function asked(subject: ConsentQuestion['subject'], uses: ConsentUse[]): ConsentAsk {
	return { question: { subject, uses } };
}

/** The answer form of a use, as `ConsentApi.answerFor` builds it. */
function answerForm(use: ConsentUse): Record<string, unknown> {
	return { type: use.type, name: use.name, connectionId: use.connectionId, settings: use.settings, node: use.node, title: use.title, label: use.label, provider: use.provider, platformNode: use.platformNode };
}

/** A member's request waiting for the workspace's admins. */
const REQUEST: ConsentRecord = {
	id: 'r-1',
	state: 'waiting',
	owner: { kind: 'org', id: 'org-me', name: 'Northwind' },
	subject: { ...OUTSIDE, publisherName: null, title: null } as ConsentRecord['subject'],
	uses: [{ type: 'mysql', label: 'MySQL', name: 'Sales DB', connectionId: 'c-9', settings: { database: 'sales' }, node: 'db_1', title: 'Read orders', provider: 'db_mysql', platformNode: true }],
	requestedBy: 'u-7',
	answeredBy: null,
	createdAt: '2026-12-20T12:00:00Z',
	updatedAt: '2026-12-20T12:00:00Z',
};

const AGENT = 'Steak company info';

// =============================================================================
// THE DIALOG: VIEWS A TO E
// =============================================================================

test('a model id typed by hand is shown as typed, with "custom" beside it: a value none of the type\'s choices holds', () => {
	const choices = [{ value: 'claude-sonnet-4-6', title: 'Sonnet 4.6', service: 'llm_anthropic', serviceTitle: 'Anthropic' }];
	const reader = { ...READER, types: [{ type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic', fields: null, scopes: [{ field: 'model', kind: 'choice', title: 'Model', choices }] }] } as IConsentReader;
	const typed = { ...LLM_MINE, settings: { model: 'my-fine-tune' } };
	// The dialog's lines
	const view = consentViewOf(asked(OUTSIDE, [LLM_MINE, typed]), reader, AGENT);
	assert.deepEqual(view.lines.map((line) => line.detail), ['model claude-sonnet-4-6', 'model my-fine-tune (custom)']);
	// The "what this agent uses" list of a grant
	const record = grant('g-1', { kind: 'user', id: 'u-1', name: 'Rod' }, OUTSIDE, [typed], '2026-12-01T00:00:00Z');
	const groups = consentGroupsOf({ grants: [record], requests: [] }, reader);
	assert.ok(JSON.stringify(groups).includes('Claude (model my-fine-tune (custom))'));
});

test('A: every use is the person\'s own: their connections, what for, Trust and Allow', () => {
	const view = consentViewOf(asked(OUTSIDE, [DB_MINE, LLM_MINE]), READER, AGENT);
	assert.equal(view.title, '"Steak company info" wants to use your connections');
	assert.equal(view.byline, 'Published by acme, outside your organization.');
	assert.deepEqual(view.lines, [
		{ key: 'db_1', name: 'Sales DB', after: ' · MySQL', detail: 'database sales', was: null, requested: null, whose: 'mine', state: 'answer', needs: null, own: null },
		{ key: 'llm_1', name: 'Claude', after: ' · Anthropic', detail: 'model claude-sonnet-4-6', was: null, requested: null, whose: 'mine', state: 'answer', needs: null, own: null },
	]);
	assert.deepEqual(view.notes, []);
	assert.deepEqual(view.buttons, [
		{ action: 'cancel', label: 'Cancel', primary: false },
		{ action: 'trust', label: 'Trust acme', primary: false },
		{ action: 'allow', label: 'Allow for this agent', primary: true },
	]);
});

test('B: a workspace connection the person does not administer needs an admin: Ask an admin and Add my own', () => {
	const view = consentViewOf(asked(OUTSIDE, [DB_ORG]), READER, AGENT);
	assert.equal(view.title, '"Steak company info" needs an admin\'s approval');
	assert.deepEqual(view.lines, [
		{ key: 'db_1', name: 'Sales DB', after: ' · MySQL', detail: 'database sales', was: null, requested: null, whose: 'Northwind', state: 'admin', needs: 'needs a workspace admin', own: { label: 'Add my own Sales DB…', request: { mode: 'override', connectionId: 'c-9' }, key: 'db_1' } },
	]);
	assert.deepEqual(view.notes, ['Sales DB belongs to the workspace. Only a workspace admin can let this agent use it. You can ask them, or use a Sales DB of your own.']);
	assert.deepEqual(view.buttons, [
		{ action: 'cancel', label: 'Cancel', primary: false },
		{ action: 'ask', label: 'Ask an admin', primary: true },
	]);
});

test('B, for a team: the team is named and only an admin of it may answer', () => {
	const view = consentViewOf(asked(OUTSIDE, [DB_TEAM]), READER, AGENT);
	assert.equal(view.lines.length, 1, 'one line for the one use');
	assert.equal(view.lines[0].whose, 'Development');
	assert.equal(view.lines[0].needs, 'needs a team admin');
	assert.deepEqual(view.notes, ['Corp MySQL belongs to Development. Only an admin of Development can let this agent use it. You can ask them, or use a Corp MySQL of your own.']);
});

test('a mix of answerable and not: the person allows theirs and asks for the rest in one step', () => {
	const view = consentViewOf(asked(OUTSIDE, [DB_ORG, LLM_MINE]), READER, AGENT);
	assert.equal(view.title, '"Steak company info" wants to use your connections');
	assert.deepEqual(view.lines.map((line) => [line.name, line.state]), [['Sales DB', 'admin'], ['Claude', 'answer']]);
	assert.deepEqual(view.buttons, [
		{ action: 'cancel', label: 'Cancel', primary: false },
		{ action: 'allowAndAsk', label: 'Allow mine and ask an admin', primary: true },
	]);
});

test('C: the admin answers a member\'s request for the workspace: Refuse, Trust for the workspace, Allow', () => {
	const view = consentViewOf({ request: REQUEST }, ADMIN_READER, AGENT);
	assert.equal(view.title, '"Steak company info" wants to use workspace connections');
	assert.equal(view.byline, 'Requested by a member · Published by acme');
	assert.equal(view.info, 'You are answering for the workspace. Everyone in it will be able to run this agent on Sales DB.');
	assert.deepEqual(view.lines, [{ key: 'db_1', name: 'Sales DB', after: ' · MySQL', detail: 'database sales', was: null, requested: null, whose: 'Northwind', state: 'answer', needs: null, own: null }]);
	assert.deepEqual(view.buttons, [
		{ action: 'refuse', label: 'Refuse', primary: false },
		{ action: 'trust', label: 'Trust acme for the workspace', primary: false },
		{ action: 'allow', label: 'Allow for this agent', primary: true },
	]);
});

test('D: a later version wants more: what was allowed is dimmed as unchanged, what is new says so', () => {
	const view = consentViewOf(asked(OUTSIDE, [{ ...DB_MINE, granted: true }, LLM_MINE]), READER, AGENT);
	assert.equal(view.title, '"Steak company info" now wants more');
	assert.equal(view.byline, 'Version 4 · Published by acme, outside your organization.');
	assert.deepEqual(view.lines.map((line) => [line.name, line.state, line.detail]), [
		['Sales DB', 'granted', 'database sales · unchanged'],
		['Claude', 'answer', 'new: model claude-sonnet-4-6'],
	]);
	assert.deepEqual(view.buttons, [
		{ action: 'cancel', label: 'Cancel', primary: false },
		{ action: 'allow', label: 'Allow the changes', primary: true },
	]);
});

test('E: inside the organization, a node that is not a platform node takes the key: why it still asks, and no Trust', () => {
	const view = consentViewOf(asked(INSIDE, [LLM_CUSTOM]), READER, 'Invoice matcher');
	assert.equal(view.title, '"Invoice matcher" contains a node that will receive your key');
	assert.equal(view.byline, 'Published by sam, inside your organization. It asks because a node in it is not a platform node.');
	assert.equal(view.lines[0].detail, 'handed to the node acme.fast_llm, which is not a platform node');
	assert.deepEqual(view.notes, [NODE_KEY_NOTE]);
	assert.equal(NODE_KEY_NOTE, 'Platform nodes use a key without exposing it. This node receives the key itself.');
	assert.deepEqual(view.buttons.map((button) => button.action), ['cancel', 'allow']);
});

test('Trust is never offered when a use involves a node that is not a platform node, outside the organization too', () => {
	const view = consentViewOf(asked(OUTSIDE, [DB_MINE, LLM_CUSTOM]), READER, AGENT);
	assert.deepEqual(view.buttons.map((button) => button.action), ['cancel', 'allow']);
	assert.deepEqual(view.notes, [NODE_KEY_NOTE]);
	const admin = consentViewOf({ request: { ...REQUEST, uses: [{ ...REQUEST.uses[0], provider: 'acme.fast_llm', platformNode: false }] } }, ADMIN_READER, AGENT);
	assert.deepEqual(admin.buttons.map((button) => button.action), ['refuse', 'allow']);
});

test('the agent is named by its registry name when the host gives no name', () => {
	assert.equal(consentViewOf(asked(OUTSIDE, [DB_MINE]), READER).title, '"acme.steak" wants to use your connections');
});

test('scoped settings in plain words: the setting, then its value', () => {
	assert.deepEqual(consentSettingWords({ model: 'claude-sonnet-4-6', databases: ['sales', 'hr'], max_rows: 10 }), ['model claude-sonnet-4-6', 'databases sales, hr', 'max rows 10']);
});

// =============================================================================
// THE CALLS EACH BUTTON MAKES, AND WHAT FOLLOWS
// =============================================================================

test('Allow for this agent answers for the person\'s uses not yet allowed, for this agent', () => {
	const calls = consentCallsOf(asked(OUTSIDE, [{ ...DB_MINE, granted: true }, LLM_MINE]), 'allow');
	assert.deepEqual(calls, [{ method: 'answer', params: { subject: OUTSIDE, uses: [answerForm(LLM_MINE)], scope: 'subject' } }]);
});

test('Trust answers the same uses for the whole publisher', () => {
	const calls = consentCallsOf(asked(OUTSIDE, [DB_MINE, LLM_MINE]), 'trust');
	assert.deepEqual(calls, [{ method: 'answer', params: { subject: OUTSIDE, uses: [answerForm(DB_MINE), answerForm(LLM_MINE)], scope: 'publisher' } }]);
});

test('Ask an admin requests the uses the person may not answer', () => {
	assert.deepEqual(consentCallsOf(asked(OUTSIDE, [DB_ORG]), 'ask'), [{ method: 'request', params: { subject: OUTSIDE, uses: [answerForm(DB_ORG)] } }]);
});

test('the mixed button answers the person\'s own and requests the rest', () => {
	assert.deepEqual(consentCallsOf(asked(OUTSIDE, [DB_ORG, LLM_MINE]), 'allowAndAsk'), [
		{ method: 'answer', params: { subject: OUTSIDE, uses: [answerForm(LLM_MINE)], scope: 'subject' } },
		{ method: 'request', params: { subject: OUTSIDE, uses: [answerForm(DB_ORG)] } },
	]);
});

test('the admin\'s answers send the request\'s uses back; Refuse refuses it; Cancel calls nothing', () => {
	assert.deepEqual(consentCallsOf({ request: REQUEST }, 'allow'), [{ method: 'answer', params: { subject: OUTSIDE, uses: REQUEST.uses, scope: 'subject' } }]);
	assert.deepEqual(consentCallsOf({ request: REQUEST }, 'trust'), [{ method: 'answer', params: { subject: OUTSIDE, uses: REQUEST.uses, scope: 'publisher' } }]);
	assert.deepEqual(consentCallsOf({ request: REQUEST }, 'refuse'), [{ method: 'refuse', id: 'r-1' }]);
	assert.deepEqual(consentCallsOf(asked(OUTSIDE, [DB_MINE]), 'cancel'), []);
});

test('after an answer the run starts again; after asking an admin it waits; after Cancel nothing runs', () => {
	const ask = asked(OUTSIDE, [DB_MINE]);
	assert.deepEqual(consentOutcomeOf(ask, 'allow', [{ refused: [] }]), { kind: 'run' });
	assert.deepEqual(consentOutcomeOf(ask, 'trust', [{ refused: [] }]), { kind: 'run' });
	assert.deepEqual(consentOutcomeOf(ask, 'ask', [{ refused: [] }]), { kind: 'waiting' });
	assert.deepEqual(consentOutcomeOf(ask, 'allowAndAsk', [{ refused: [] }, { refused: [] }]), { kind: 'waiting' });
	assert.deepEqual(consentOutcomeOf(ask, 'cancel', []), { kind: 'close' });
	assert.deepEqual(consentOutcomeOf({ request: REQUEST }, 'allow', [{ refused: [] }]), { kind: 'done' });
	assert.deepEqual(consentOutcomeOf({ request: REQUEST }, 'refuse', [{}]), { kind: 'done' });
});

test('the waiting words: when it was asked, whose admins answer it, and that it goes ahead by itself', () => {
	const at = (owner: ConsentRecord['owner'], updatedAt: string | null): ConsentRecord => ({ ...REQUEST, owner, createdAt: null, updatedAt });
	assert.equal(waitingWordsOf([at(TEAM, '2026-12-21T00:42:00')]), 'Asked on 21 Dec at 00:42: waiting for an admin of Development. Nothing runs until one allows it; then it goes ahead by itself.');
	assert.equal(waitingWordsOf([at(ORG, null)]), 'Asked: waiting for a workspace admin. Nothing runs until one allows it; then it goes ahead by itself.');
	assert.equal(waitingWordsOf([]), 'Asked: waiting for an admin. Nothing runs until one allows it; then it goes ahead by itself.');
	assert.deepEqual([1, 3].map(waitingConsentLine), ['1 request waits for your answer', '3 requests wait for your answer']);
});

test('a use the server refused keeps the dialog open with its words, and nothing runs', () => {
	const outcome = consentOutcomeOf(asked(OUTSIDE, [DB_MINE]), 'allow', [{ refused: [{ type: 'mysql', name: 'Sales DB', connectionId: 'c-1', text: 'Sales DB (yours) cannot be allowed by you' }] }]);
	assert.deepEqual(outcome, { kind: 'refused', text: 'Sales DB (yours) cannot be allowed by you.' });
});

// =============================================================================
// THE PANEL
// =============================================================================

/** A record's subject by its ids; the display names are null (none known). */
type SubjectIds = Pick<ConsentRecord['subject'], 'kind' | 'publisherOrgId' | 'publisher' | 'name' | 'version'>;

/** A grant. */
function grant(id: string, owner: ConsentRecord['owner'], subject: SubjectIds, uses: ConsentRecord['uses'], createdAt: string): ConsentRecord {
	return { id, state: 'granted', owner, subject: { publisherName: null, title: null, ...subject } as ConsentRecord['subject'], uses, requestedBy: null, answeredBy: 'u-1', createdAt, updatedAt: createdAt };
}

const CLAUDE_USE = { type: 'anthropic', label: 'Anthropic', name: 'Claude', connectionId: 'c-2', settings: { model: 'claude-sonnet-4-6' }, node: 'llm_1', provider: 'llm_anthropic', platformNode: true };
const MINE = { kind: 'user' as const, id: 'u-1', name: 'Rod' };
const ORG = { kind: 'org' as const, id: 'org-me', name: 'Northwind' };
const TEAM = { kind: 'team' as const, id: 't-dev', name: 'Development' };

const LISTING: ConsentListing = {
	requests: [REQUEST],
	grants: [
		grant('g-1', MINE, { kind: 'publisher', publisherOrgId: 'org-acme', publisher: 'acme', name: '', version: null }, [CLAUDE_USE], '2026-12-12T12:00:00Z'),
		grant('g-2', ORG, { kind: 'publisher', publisherOrgId: 'org-rr', publisher: 'rocketride', name: '', version: null }, [CLAUDE_USE], '2026-11-02T12:00:00Z'),
		grant('g-3', MINE, OUTSIDE, [REQUEST.uses[0], CLAUDE_USE], '2026-12-12T12:00:00Z'),
		grant('g-4', MINE, INSIDE, [{ ...CLAUDE_USE, node: 'fast_1', provider: 'acme.fast_llm', settings: {}, platformNode: false }], '2026-12-14T12:00:00Z'),
		grant('g-5', TEAM, { kind: 'pipeline', publisherOrgId: 'org-nw', publisher: 'northwind', name: 'northwind.leads', version: 1 }, [{ ...REQUEST.uses[0], name: 'Corp MySQL', settings: { database: 'inventory' } }], '2026-12-01T12:00:00Z'),
	],
};

test('the panel: waiting requests, trusted publishers and allowed agents, each with whose it is and since when', () => {
	const groups = consentGroupsOf(LISTING, READER);
	assert.deepEqual(
		groups.waiting.map((row) => [row.title, row.publisher, row.detail, row.whose, row.verb, row.lock]),
		[['acme.steak', 'acme', 'A member asks to use Sales DB (database sales) · 20 Dec', 'Northwind', 'Answer…', null]],
	);
	assert.deepEqual(
		groups.publishers.map((row) => [row.title, row.publisher, row.detail, row.whose, row.verb, row.lock]),
		[
			['acme', null, 'Any of their agents may use Claude · since 12 Dec', 'mine', 'Stop trusting', null],
			['rocketride', null, 'Trusted for Northwind: any of their agents may use Claude · since 2 Nov', 'Northwind', null, 'workspace admins'],
		],
	);
	assert.deepEqual(
		groups.agents.map((row) => [row.title, row.publisher, row.detail, row.whose, row.verb, row.lock]),
		[
			['acme.steak', 'acme', 'Sales DB (database sales) · Claude (model claude-sonnet-4-6) · since 12 Dec', 'mine', 'Revoke', null],
			['sam.invoices', 'sam', 'Claude, handed to acme.fast_llm · since 14 Dec', 'mine', 'Revoke', null],
			['northwind.leads', 'northwind', 'Corp MySQL (database inventory) · since 1 Dec', 'Development', null, 'team admins'],
		],
	);
});

test('who may revoke: the owner for their own, an admin of the team or the workspace for theirs', () => {
	const [, orgTrust, mine, , teamGrant] = LISTING.grants;
	assert.deepEqual([mine, orgTrust, teamGrant].map((record) => mayRevoke(record, MEMBER)), [true, false, false]);
	assert.deepEqual([mine, orgTrust, teamGrant].map((record) => mayRevoke(record, ADMIN)), [true, true, true]);
	const teamAdmin = { ...MEMBER, teamsAdministered: [{ id: 't-dev', name: 'Development' }] };
	assert.deepEqual([orgTrust, teamGrant].map((record) => mayRevoke(record, teamAdmin)), [false, true]);
	// An admin sees Revoke and Stop trusting where the member saw the level's name
	const groups = consentGroupsOf(LISTING, ADMIN_READER);
	assert.deepEqual([groups.publishers[1].verb, groups.agents[2].verb, groups.agents[2].lock], ['Stop trusting', 'Revoke', null]);
});

test('the waiting count is the number of requests the person may answer', () => {
	assert.equal(waitingCountOf(LISTING), 1);
	assert.equal(waitingCountOf({ grants: LISTING.grants, requests: [] }), 0);
	assert.equal(waitingCountOf(null), 0);
});

test('the revoke confirmation: its title and verb', () => {
	assert.deepEqual(revokeConfirmOf(LISTING.grants[2]), { title: 'Revoke "acme.steak"?', message: 'Runs of acme.steak that rely on this to use your connections are ended, and their next start will ask again.', confirmLabel: 'Revoke' });
	assert.deepEqual(revokeConfirmOf(LISTING.grants[0]), { title: 'Stop trusting acme?', message: "Runs of acme's agents that rely on this to use your connections are ended, and their next start will ask again.", confirmLabel: 'Stop trusting' });
});

test('no word says or implies that consent protects against a harmful agent', () => {
	const views = [
		consentViewOf(asked(OUTSIDE, [DB_MINE, LLM_MINE]), READER, AGENT),
		consentViewOf(asked(OUTSIDE, [DB_ORG, LLM_MINE]), READER, AGENT),
		consentViewOf(asked(INSIDE, [LLM_CUSTOM]), READER, AGENT),
		consentViewOf({ request: REQUEST }, ADMIN_READER, AGENT),
	];
	const groups = consentGroupsOf(LISTING, READER);
	const words = JSON.stringify([views, groups.waiting, groups.publishers, groups.agents, NODE_KEY_NOTE, waitingWordsOf(LISTING.requests), waitingConsentLine(2), LISTING.grants.map(revokeConfirmOf)]);
	assert.ok(words.length > 400, 'the words were drawn');
	assert.doesNotMatch(words, /protect|malicious|harm|safe|secur/i);
});

// =============================================================================
// NAMES BESIDE THE IDS
// =============================================================================

/** The outside agent as the server names it beside its ids: the organization's and the agent's display names. */
const NAMED = { ...OUTSIDE, publisherName: 'Acme Analytics', title: 'Steak company info' } as ConsentQuestion['subject'];

test('the dialog names the publisher organization and the agent; the address is shown small beneath; the ids go back as they were', () => {
	const view = consentViewOf(asked(NAMED, [DB_MINE]), READER);
	assert.equal(view.title, '"Steak company info" wants to use your connections');
	assert.equal(view.byline, 'Published by Acme Analytics, outside your organization.');
	assert.equal(view.address, 'acme.steak');
	assert.deepEqual(
		view.buttons.map((entry) => entry.label),
		['Cancel', 'Trust Acme Analytics', 'Allow for this agent'],
	);
	const [call] = consentCallsOf(asked(NAMED, [DB_MINE]), 'allow');
	assert.deepEqual(call.method === 'answer' ? [call.params.subject.publisherOrgId, call.params.subject.name, call.params.subject.publisher] : null, ['org-acme', 'acme.steak', 'acme']);
});

test('with no names the ids are shown, and nothing beneath repeats them', () => {
	const view = consentViewOf(asked(OUTSIDE, [DB_MINE]), READER);
	assert.deepEqual([view.title, view.byline, view.address], ['"acme.steak" wants to use your connections', 'Published by acme, outside your organization.', null]);
});

test("the admin's form names them too", () => {
	const view = consentViewOf({ request: { ...REQUEST, subject: { ...REQUEST.subject, publisherName: 'Acme Analytics', title: 'Steak company info' } as ConsentRecord['subject'] } }, ADMIN_READER);
	assert.equal(view.title, '"Steak company info" wants to use workspace connections');
	assert.equal(view.byline, 'Requested by a member · Published by Acme Analytics');
	assert.equal(view.address, 'acme.steak');
	assert.ok(view.buttons.some((entry) => entry.label === 'Trust Acme Analytics for the workspace'));
});

test('the allowed list names the agent and its publisher, the address beneath; a trusted publisher by its name, its developer id beneath', () => {
	const named = (record: ConsentRecord): ConsentRecord => ({ ...record, subject: { ...record.subject, publisherName: 'Acme Analytics', ...(record.subject.kind === 'publisher' ? {} : { title: 'Steak company info' }) } as ConsentRecord['subject'] });
	const groups = consentGroupsOf({ requests: [named(REQUEST)], grants: [named(LISTING.grants[0]), named(LISTING.grants[2])] }, READER);
	assert.deepEqual(
		[...groups.waiting, ...groups.publishers, ...groups.agents].map((row) => [row.title, row.publisher, row.address]),
		[
			['Steak company info', 'Acme Analytics', 'acme.steak'],
			['Acme Analytics', null, 'acme'],
			['Steak company info', 'Acme Analytics', 'acme.steak'],
		],
	);
	assert.equal(revokeConfirmOf(named(LISTING.grants[2])).title, 'Revoke "Steak company info"?');
	assert.equal(revokeConfirmOf(named(LISTING.grants[0])).title, 'Stop trusting Acme Analytics?');
	// No names: the ids, nothing beneath
	assert.deepEqual(
		consentGroupsOf(LISTING, READER).agents.map((row) => row.address),
		[null, null, null],
	);
});

test("a use whose connection's name is its type's label says the name once, then \"connection\"; another name is followed by its type", () => {
	const view = consentViewOf(asked(OUTSIDE, [{ ...DB_MINE, name: 'mysql' }, LLM_MINE]), READER, AGENT);
	assert.deepEqual(
		view.lines.map((line) => [line.name, (line as { after?: unknown }).after]),
		[
			['mysql', ' connection'],
			['Claude', ' · Anthropic'],
		],
	);
});

// =============================================================================
// WHO ASKED
// =============================================================================

test("a waiting request names the member who asked, as the server gives the name; 'a member' only when it gives none", () => {
	const named = { ...REQUEST, requestedByName: 'Mia Member' } as ConsentRecord;
	assert.equal(consentViewOf({ request: named }, ADMIN_READER, AGENT).byline, 'Requested by Mia Member · Published by acme');
	assert.equal(consentGroupsOf({ requests: [named], grants: [] }, ADMIN_READER).waiting[0].detail, 'Mia Member asks to use Sales DB (database sales) · 20 Dec');
	// None given: a member
	assert.equal(consentViewOf({ request: { ...REQUEST, requestedByName: null } as ConsentRecord }, ADMIN_READER, AGENT).byline, 'Requested by a member · Published by acme');
	// The reader's own request: you
	const own = { ...named, requestedBy: 'u-1' } as ConsentRecord;
	assert.equal(consentViewOf({ request: own }, ADMIN_READER, AGENT).byline, 'Requested by you · Published by acme');
	assert.equal(consentGroupsOf({ requests: [own], grants: [] }, ADMIN_READER).waiting[0].detail, 'You ask to use Sales DB (database sales) · 20 Dec');
});

// =============================================================================
// A USE THAT ASKS FOR MORE THAN WAS GRANTED
// =============================================================================

test('D, widened: a version whose only use asks for more than an earlier grant is "now wants more": what is new against what was granted, no Trust', () => {
	const widened = { ...LLM_MINE, settings: { model: 'mock-model-2' }, grantedSettings: { model: 'mock-model' } } as ConsentUse;
	const view = consentViewOf(asked(OUTSIDE, [widened]), READER, AGENT);
	assert.equal(view.title, '"Steak company info" now wants more');
	assert.equal(view.byline, 'Version 4 · Published by acme, outside your organization.');
	assert.deepEqual(
		view.lines.map((line) => [line.name, line.state, line.detail, (line as { was?: unknown }).was]),
		[['Claude', 'answer', 'model mock-model-2', 'was: model mock-model']],
	);
	assert.deepEqual(view.buttons, [
		{ action: 'cancel', label: 'Cancel', primary: false },
		{ action: 'allow', label: 'Allow the changes', primary: true },
	]);
});

test('D, mixed: a widened use, a new one and one unchanged: each says what it is', () => {
	const widened = { ...DB_MINE, settings: { database: 'sales', may_write: true }, grantedSettings: { database: 'sales' } } as ConsentUse;
	const view = consentViewOf(asked(OUTSIDE, [widened, LLM_MINE, { ...LLM_MINE, node: 'llm_2', granted: true }]), READER, AGENT);
	assert.equal(view.title, '"Steak company info" now wants more');
	assert.deepEqual(
		view.lines.map((line) => [line.key, line.state, line.detail, (line as { was?: unknown }).was ?? null]),
		[
			['db_1', 'answer', 'database sales · may write true', 'was: database sales'],
			['llm_1', 'answer', 'new: model claude-sonnet-4-6', null],
			['llm_2', 'granted', 'model claude-sonnet-4-6 · unchanged', null],
		],
	);
});

// =============================================================================
// A REQUEST ALREADY WAITING
// =============================================================================

test('a use already asked of an admin says when and of whom, and the button asks again', () => {
	// Asked at nine on 19 Dec where the test runs: the words give the local date
	const requested = { ...DB_ORG, requested: { at: new Date(2026, 11, 19, 9).toISOString(), of: 'org' } } as ConsentUse;
	const view = consentViewOf(asked(OUTSIDE, [requested]), READER, AGENT);
	assert.equal((view.lines[0] as { requested?: unknown }).requested, 'Asked on 19 Dec: waiting for a workspace admin');
	assert.deepEqual(view.buttons, [
		{ action: 'cancel', label: 'Cancel', primary: false },
		{ action: 'ask', label: 'Ask again', primary: true },
	]);
	// A team's: the team is named
	const team = consentViewOf(asked(OUTSIDE, [{ ...DB_TEAM, requested: { at: new Date(2026, 11, 19, 9).toISOString(), of: 'team' } } as ConsentUse]), READER, AGENT);
	assert.equal((team.lines[0] as { requested?: unknown }).requested, 'Asked on 19 Dec: waiting for a Development admin');
	// Not asked yet: nothing said, and the button asks an admin
	const fresh = consentViewOf(asked(OUTSIDE, [DB_ORG]), READER, AGENT);
	assert.equal((fresh.lines[0] as { requested?: unknown }).requested ?? null, null);
	assert.equal(fresh.buttons[1].label, 'Ask an admin');
});

test("adding one's own connection from the question for a use answers that use, on the new connection, for this agent", () => {
	const question = { subject: OUTSIDE, uses: [DB_ORG, LLM_MINE] };
	assert.deepEqual(ownConnectionCallOf(question, 'db_1', 'c-new'), { method: 'answer', params: { subject: OUTSIDE, uses: [{ ...answerForm(DB_ORG), connectionId: 'c-new' }], scope: 'subject' } });
	assert.equal(ownConnectionCallOf(question, 'nope', 'c-new'), null);
});

// =============================================================================
// WHAT A REVOKE DOES
// =============================================================================

test('the revoke confirmation says the runs it allowed are ended and the next start asks again', () => {
	const named = (record: ConsentRecord): ConsentRecord => ({ ...record, subject: { ...record.subject, publisherName: 'Acme Analytics', ...(record.subject.kind === 'publisher' ? {} : { title: 'Steak company info' }) } as ConsentRecord['subject'] });
	assert.equal(revokeConfirmOf(named(LISTING.grants[2])).message, 'Runs of Steak company info that rely on this to use your connections are ended, and their next start will ask again.');
	assert.equal(revokeConfirmOf(named(LISTING.grants[0])).message, "Runs of Acme Analytics's agents that rely on this to use your connections are ended, and their next start will ask again.");
	assert.equal(revokeConfirmOf(LISTING.grants[4]).message, "Runs of northwind.leads that rely on this to use Development's connections are ended, and their next start will ask again.");
	assert.equal(revokeConfirmOf(named(LISTING.grants[1])).message, "Runs of Acme Analytics's agents that rely on this to use the workspace's connections are ended, and their next start will ask again.");
});
