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
 * node:test suite for the credential line's own rules: a superseded load
 * sends no automatic pick, a line's identity covers its keyring, pipeline,
 * node and type, a load asks for the node's state under the project id with
 * the node's type, a failed reload stays visible beside the last answer, and
 * a disabled line keeps its dropdown closed. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React, { createRef } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import type { CredentialSummary, CredentialsApi } from './api';
import { CredentialLineView, credentialLineKey, loadCredentialLine } from './CredentialLine';
import type { ICredentialLineViewProps, ILineSnapshot } from './CredentialLine';
import { createMemoryCredentialsApi } from './memoryApi';

// =============================================================================
// FIXTURES
// =============================================================================

/** The pipeline's `.pipe` project id. */
const PIPE = 'docBrain';

const MINE: CredentialSummary = { id: 'mine-1', scope: 'user', scopeName: 'Rod', type: 'qdrant', name: 'local-qdrant', origin: 'http://localhost:6333', status: 'active' };
const TEAM: CredentialSummary = { id: 'team-1', scope: 'team', scopeName: 'Platform', type: 'qdrant', name: 'prod-vectors', origin: 'https://qdrant.acme.io:6333', status: 'active' };

const noop = (): void => undefined;

/**
 * Draws the line's view with the given state, everything else at rest.
 *
 * @param overrides - The props under test.
 * @returns The markup.
 */
function drawView(overrides: Partial<ICredentialLineViewProps> & { snapshot: ILineSnapshot | null }): string {
	const props: ICredentialLineViewProps = { typeLabel: 'Qdrant', labelId: 'rr-credential-qdrant_1-label', loadError: null, actionError: null, inert: false, menuOpen: false, anchorRef: createRef<HTMLSpanElement>(), onRetry: noop, onToggleMenu: noop, onCloseMenu: noop, onChoose: noop, onAdd: noop, ...overrides };
	return renderToStaticMarkup(<CredentialLineView {...props} />);
}

// =============================================================================
// TESTS
// =============================================================================

test('a superseded load sends no automatic pick; the latest one sends exactly one', async () => {
	// The one usable credential, and a seam that counts the picks sent
	const memory = createMemoryCredentialsApi({ credentials: [TEAM] });
	memory.declareNode(PIPE, 'qdrant_1', 'qdrant');
	let picks = 0;
	const api: CredentialsApi = { ...memory, pick: async (projectId, nodeId, credentialId) => { picks += 1; return memory.pick(projectId, nodeId, credentialId); } };
	const host = { api, projectId: PIPE };

	// A newer load started while this one waited: it stops before picking and shows nothing
	assert.equal(await loadCredentialLine(host, 'qdrant_1', 'qdrant', { tried: { current: null }, pending: { current: null }, isCurrent: () => false }), null);
	assert.equal(picks, 0);

	// The latest load picks the only credential once, and shows it picked
	const snapshot = await loadCredentialLine(host, 'qdrant_1', 'qdrant', { tried: { current: null }, pending: { current: null }, isCurrent: () => true });
	assert.equal(picks, 1);
	assert.equal(snapshot?.state.state, 'satisfied');
	assert.equal(snapshot?.state.pickId, 'team-1');
});

test('a load that starts while an automatic pick is in flight waits for it, and shows the pick', async () => {
	// The pick is held at a gate, so the second load starts while the first one's pick is pending
	const memory = createMemoryCredentialsApi({ credentials: [TEAM] });
	memory.declareNode(PIPE, 'qdrant_1', 'qdrant');
	let release: () => void = noop;
	const gate = new Promise<void>((resolve) => {
		release = resolve;
	});
	const api: CredentialsApi = { ...memory, pick: async (projectId, nodeId, credentialId) => { await gate; return memory.pick(projectId, nodeId, credentialId); } };
	const host = { api, projectId: PIPE };
	const tried: { current: string | null } = { current: null };
	const pending: { current: Promise<unknown> | null } = { current: null };
	let latest = 1;

	// The first load reaches its automatic pick and waits at the gate
	const first = loadCredentialLine(host, 'qdrant_1', 'qdrant', { tried, pending, isCurrent: () => latest === 1 });
	await new Promise((resolve) => setImmediate(resolve));
	assert.notEqual(pending.current, null);

	// A second load supersedes it; once the pick lands, the second shows it picked, never "missing"
	latest = 2;
	const second = loadCredentialLine(host, 'qdrant_1', 'qdrant', { tried, pending, isCurrent: () => latest === 2 });
	release();
	assert.equal(await first, null);
	const shown = await second;
	assert.equal(shown?.state.state, 'satisfied');
	assert.equal(shown?.state.pickId, 'team-1');
});

test("a line's identity is its keyring, pipeline, node and type, so a change of any starts a fresh line", () => {
	const api = createMemoryCredentialsApi();
	const base = credentialLineKey({ api, projectId: PIPE }, 'qdrant_1', 'qdrant');
	assert.equal(credentialLineKey({ api, projectId: PIPE }, 'qdrant_1', 'qdrant'), base);
	assert.notEqual(credentialLineKey({ api, projectId: 'helpdesk' }, 'qdrant_1', 'qdrant'), base);
	assert.notEqual(credentialLineKey({ api: createMemoryCredentialsApi(), projectId: PIPE }, 'qdrant_1', 'qdrant'), base);
	assert.notEqual(credentialLineKey({ api, projectId: PIPE }, 'qdrant_2', 'qdrant'), base);
	assert.notEqual(credentialLineKey({ api, projectId: PIPE }, 'qdrant_1', 'google'), base);
	assert.notEqual(credentialLineKey(null, 'qdrant_1', 'qdrant'), base);
});

test("a load asks the keyring for the node's state under the project id, with the node's credential type", async () => {
	// A seam that records what the line asked for, over the stand-in
	const memory = createMemoryCredentialsApi({ credentials: [MINE, TEAM] });
	const asked: Array<[string, string, string]> = [];
	const api: CredentialsApi = { ...memory, state: async (projectId, nodeId, type) => { asked.push([projectId, nodeId, type]); return memory.state(projectId, nodeId, type); } };

	// Two to choose from: no automatic pick, so the state is read once
	const snapshot = await loadCredentialLine({ api, projectId: PIPE }, 'qdrant_1', 'qdrant', { tried: { current: null }, pending: { current: null }, isCurrent: () => true });
	assert.deepEqual(asked, [[PIPE, 'qdrant_1', 'qdrant']]);
	assert.equal(snapshot?.state.type, 'qdrant');
	assert.equal(snapshot?.state.state, 'missing');
});

test('a reload that fails after an answer keeps the answer and shows the error with Retry', () => {
	const satisfied: ILineSnapshot = { state: { nodeId: 'qdrant_1', type: 'qdrant', pickId: 'team-1', scopes: [], state: 'satisfied' }, usable: [TEAM] };
	const markup = drawView({ snapshot: satisfied, loadError: 'socket closed' });
	assert.match(markup, /prod-vectors/);
	assert.match(markup, /Could not refresh your Qdrant credentials: socket closed/);
	assert.match(markup, />Retry</);

	// The first load's failure is still its own state, with nothing else shown
	const first = drawView({ snapshot: null, loadError: 'socket closed' });
	assert.match(first, /Could not read your Qdrant credentials: socket closed/);
	assert.doesNotMatch(first, /prod-vectors/);
});

test('Retry is disabled while the line is inert, after the first load and after a later one', () => {
	const satisfied: ILineSnapshot = { state: { nodeId: 'qdrant_1', type: 'qdrant', pickId: 'team-1', scopes: [], state: 'satisfied' }, usable: [TEAM] };
	const enabled = /<button type="button">Retry<\/button>/;
	const disabled = /<button type="button" disabled="">Retry<\/button>/;
	// Enabled: both Retry buttons can be pressed
	assert.match(drawView({ snapshot: null, loadError: 'socket closed' }), enabled);
	assert.match(drawView({ snapshot: satisfied, loadError: 'socket closed' }), enabled);
	// Inert (disabled, or a pick or load in flight): neither can
	assert.match(drawView({ snapshot: null, loadError: 'socket closed', inert: true }), disabled);
	assert.match(drawView({ snapshot: satisfied, loadError: 'socket closed', inert: true }), disabled);
});

test('a line disabled while its dropdown is open draws no choices', () => {
	const choose: ILineSnapshot = { state: { nodeId: 'qdrant_1', type: 'qdrant', scopes: [], state: 'missing' }, usable: [MINE, TEAM] };
	// Enabled and open: the grouped choices are there
	const open = drawView({ snapshot: choose, menuOpen: true });
	assert.match(open, /role="menuitemradio"/);
	assert.match(open, /local-qdrant/);
	// Disabled with the dropdown still marked open: no choice can be made
	const inert = drawView({ snapshot: choose, menuOpen: true, inert: true });
	assert.doesNotMatch(inert, /role="menuitemradio"/);
	assert.doesNotMatch(inert, /Add credential/);
});
