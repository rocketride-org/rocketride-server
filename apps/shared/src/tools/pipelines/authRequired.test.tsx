// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the offer a run refused with `TASK_AUTH_REQUIRED`
 * shows: the code decides (never the text), the offer names the pipeline and
 * lists the nodes the server names with their reasons (its words when it
 * names none), and its one action opens Settings at the agent's Agent
 * Connections page through `host.openPage`. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { authOfferOf, authOfferText, CHOOSE_CONNECTIONS, connectionsSectionOf, isAuthRequiredRefusal, missingNodesOf, nodeLine, NODES_WITHOUT_CONNECTION, openSettingsAt, pipelineKeyOf, TASK_AUTH_REQUIRED } from './authRequired';
import { AuthRequiredMessage } from './components/AuthRequiredMessage';

// =============================================================================
// Fixtures
// =============================================================================

/** The nodes a refusal lists, as the server sends them. */
const MISSING = [
	{ node: 'qdrant_1', type: 'qdrant', reason: 'no connection chosen' },
	{ node: 'qdrant_2', type: 'qdrant', reason: 'needs additional access', scopes: ['docs'], credentialId: 'row-1' },
];

/** A refusal as the SDK throws it: an Error carrying the server's code and the fields it lists. */
function refusal(code: string, message: string, fields: Record<string, unknown> = {}): Error & Record<string, unknown> {
	return Object.assign(new Error(message), { code, ...fields });
}

// =============================================================================
// Tests
// =============================================================================

describe('isAuthRequiredRefusal', () => {
	it('is decided by the code, never by the message', () => {
		assert.equal(isAuthRequiredRefusal(refusal(TASK_AUTH_REQUIRED, 'reworded')), true);
		assert.equal(isAuthRequiredRefusal(refusal('TASK_ENV_CHANGED', 'The pipeline needs a credential')), false);
		assert.equal(isAuthRequiredRefusal(new Error(TASK_AUTH_REQUIRED)), false);
		assert.equal(isAuthRequiredRefusal(TASK_AUTH_REQUIRED), false);
		assert.equal(isAuthRequiredRefusal(null), false);
	});
});

describe('missingNodesOf and pipelineKeyOf', () => {
	it('reads the SDK fields, else the packet the SDK keeps', () => {
		assert.deepEqual(missingNodesOf(refusal(TASK_AUTH_REQUIRED, 'm', { missing: MISSING })), [
			{ node: 'qdrant_1', type: 'qdrant', reason: 'no connection chosen' },
			{ node: 'qdrant_2', type: 'qdrant', reason: 'needs additional access', scopes: ['docs'], credentialId: 'row-1' },
		]);
		const older = refusal(TASK_AUTH_REQUIRED, 'm', { dapResult: { missing: MISSING.slice(0, 1), pipelineKey: 'dev:p' } });
		assert.deepEqual(missingNodesOf(older), [{ node: 'qdrant_1', type: 'qdrant', reason: 'no connection chosen' }]);
		assert.equal(pipelineKeyOf(older), 'dev:p');
	});

	it('reads nothing from what is not a list of nodes', () => {
		assert.deepEqual(missingNodesOf(refusal(TASK_AUTH_REQUIRED, 'm', { missing: [null, 'q', { node: 'q', type: 'qdrant' }] })), []);
		assert.deepEqual(missingNodesOf('TASK_AUTH_REQUIRED'), []);
		assert.equal(pipelineKeyOf(refusal(TASK_AUTH_REQUIRED, 'm', { pipelineKey: 7 })), '');
	});
});

describe('connectionsSectionOf', () => {
	it("opens the agent's own page, its key escaped as the server's authUrl names it", () => {
		// The same id types.connections_url puts in ?settings= for 'dev:docBrain'
		assert.equal(connectionsSectionOf('dev:docBrain'), 'agent-connections:agent:dev%3AdocBrain');
	});

	it("opens the group's Agents page without a key", () => {
		assert.equal(connectionsSectionOf(''), 'agent-connections:agents');
	});
});

describe('authOfferOf', () => {
	it('names the pipeline, lists the nodes and opens the agent', () => {
		const offer = authOfferOf(refusal(TASK_AUTH_REQUIRED, 'The pipeline needs a credential for ...', { missing: MISSING, pipelineKey: 'dev:docBrain' }), 'Doc Brain');

		assert.ok(offer);
		assert.match(offer.message, /^Doc Brain cannot start: some nodes have no connection they may use/);
		assert.equal(offer.nodes.length, 2);
		assert.equal(offer.detail, '');
		assert.equal(offer.section, 'agent-connections:agent:dev%3AdocBrain');
		assert.equal(offer.confirmLabel, CHOOSE_CONNECTIONS);
	});

	it("quotes the server's words when it lists no nodes, and lands on the Agents page without a key", () => {
		const offer = authOfferOf(refusal(TASK_AUTH_REQUIRED, ' The pipeline needs a credential for "q" '), '  ');

		assert.ok(offer);
		assert.match(offer.message, /^This agent cannot start/);
		assert.deepEqual(offer.nodes, []);
		assert.equal(offer.detail, 'The pipeline needs a credential for "q"');
		assert.equal(offer.section, 'agent-connections:agents');
	});

	it('says one node when one is listed', () => {
		const offer = authOfferOf(refusal(TASK_AUTH_REQUIRED, 'm', { missing: MISSING.slice(0, 1) }), 'p');

		assert.match(offer?.message ?? '', /one node has no connection it may use\. Choose its connection/);
	});

	it('leaves any other refusal to the host', () => {
		assert.equal(authOfferOf(refusal('TASK_ENV_CHANGED', 'm'), 'p'), null);
		assert.equal(authOfferOf(new Error('boom'), 'p'), null);
	});
});

describe('authOfferText', () => {
	it('names each node and why after the heading', () => {
		const offer = authOfferOf(refusal(TASK_AUTH_REQUIRED, 'm', { missing: MISSING }), 'Doc Brain');

		assert.ok(offer);
		assert.equal(authOfferText(offer), `${offer.message} ${NODES_WITHOUT_CONNECTION}: qdrant_1 (qdrant): no connection chosen; qdrant_2 (qdrant): needs additional access: docs.`);
	});

	it('adds what a connection lacks only when the server named the connection', () => {
		// Without credentialId the scopes are the node's whole needs, not what any connection lacks
		const reduced = { node: 'qdrant_3', type: 'qdrant', reason: 'the Qdrant connection your team chose for it does not allow everything the node needs', scopes: ['read', 'docs'] };
		// The per-call mark is never a name to show
		const perCall = { node: 'qdrant_4', type: 'qdrant', reason: 'lists no collection', scopes: ['/per-call'], credentialId: 'row-4' };
		const offer = authOfferOf(refusal(TASK_AUTH_REQUIRED, 'm', { missing: [reduced, perCall] }), 'p');

		assert.ok(offer);
		assert.equal(nodeLine(offer.nodes[0]), `qdrant_3 (qdrant): ${reduced.reason}`);
		assert.equal(nodeLine(offer.nodes[1]), 'qdrant_4 (qdrant): lists no collection');
		assert.equal(offer.nodes[0].credentialId, undefined);
	});

	it("carries the server's words when it listed no nodes", () => {
		const offer = authOfferOf(refusal(TASK_AUTH_REQUIRED, 'needs a credential'), 'p');

		assert.ok(offer);
		assert.equal(authOfferText(offer), `${offer.message} needs a credential`);
	});
});

describe('openSettingsAt', () => {
	it('asks the host for the Settings page, at the section', () => {
		const sent: Array<[string, unknown]> = [];

		openSettingsAt({ emitOp: (op, params) => void sent.push([op, params]) }, 'agent-connections:agent:dev%3Ap');

		assert.deepEqual(sent, [['host.openPage', { page: 'settings', args: ['agent-connections:agent:dev%3Ap'] }]]);
	});
});

describe('AuthRequiredMessage', () => {
	it('lists each node with its type and reason under the heading', () => {
		const offer = authOfferOf(refusal(TASK_AUTH_REQUIRED, 'm', { missing: MISSING }), 'Doc Brain');
		assert.ok(offer);

		const markup = renderToStaticMarkup(<AuthRequiredMessage offer={offer} />);

		assert.ok(markup.includes(NODES_WITHOUT_CONNECTION));
		assert.ok(markup.includes('qdrant_1') && markup.includes(' (qdrant): no connection chosen'));
		assert.ok(markup.includes('qdrant_2') && markup.includes(' (qdrant): needs additional access'));
		assert.equal(markup.match(/<li>/g)?.length, 2);
	});

	it("shows the server's words when no node is listed", () => {
		const offer = authOfferOf(refusal(TASK_AUTH_REQUIRED, 'needs a credential'), 'p');
		assert.ok(offer);

		const markup = renderToStaticMarkup(<AuthRequiredMessage offer={offer} />);

		assert.ok(markup.includes('needs a credential'));
		assert.ok(!markup.includes('<ul'));
	});
});
