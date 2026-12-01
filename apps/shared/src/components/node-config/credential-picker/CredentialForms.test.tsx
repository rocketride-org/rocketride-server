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
 * Smoke tests for the credential picker's surfaces as first drawn: the node
 * form shows the credential line in place of the credential's fields, a host
 * without a keyring (no provider, or a provider with no client or no project
 * id) gets a plain note, and the Add credential dialog renders the
 * credential's property definitions through the form's own widgets, a secret
 * as a password input, with the owner choice and the name's rule as its hint.
 * Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ServiceProperty } from 'rocketride';

import NodeConfigForm from '../NodeConfigForm';
import type { INodeSchema } from '../model';
import AddCredentialDialog, { CredentialTestView } from './AddCredentialDialog';
import { CredentialsProvider } from './CredentialsContext';
import { createMemoryCredentialsApi } from './memoryApi';

// =============================================================================
// FIXTURES
// =============================================================================

/** A Qdrant credential's fields, resolved. */
const FIELDS: ServiceProperty[] = [
	{ name: 'url', type: 'string', title: 'Server', required: true, path: 'url' },
	{ name: 'apikey', type: 'string', title: 'API key', secret: true, path: 'apikey' },
];

/** A Qdrant node whose schema still lists the credential's fields beside its own. */
const SCHEMA: INodeSchema = {
	properties: [{ name: 'collection', type: 'string', title: 'Collection', path: 'collection' }, ...FIELDS],
	credentials: { type: 'qdrant', properties: FIELDS },
};

const noop = (): void => undefined;

/** The pipeline's `.pipe` project id. */
const PIPE = 'docBrain';

/**
 * Draws the node form for the Qdrant node.
 *
 * @param withHost - Whether a keyring host wraps it.
 * @returns The markup.
 */
function drawForm(withHost: boolean): string {
	const form = <NodeConfigForm schema={SCHEMA} config={{}} onChange={noop} onSubmit={noop} nodeId="qdrant_1" />;
	return renderToStaticMarkup(withHost ? <CredentialsProvider api={createMemoryCredentialsApi()} projectId={PIPE}>{form}</CredentialsProvider> : form);
}

// =============================================================================
// THE NODE FORM
// =============================================================================

test("the node form shows the credential line and none of the credential's fields", () => {
	const markup = drawForm(true);
	assert.match(markup, />Credential</);
	// The first draw, before the keyring answers
	assert.match(markup, /Checking the Qdrant credential/);
	// The node's own field is there; the server and key belong to the credential
	assert.match(markup, /id="rr-cfg-qdrant_1-collection"/);
	assert.doesNotMatch(markup, /rr-cfg-qdrant_1-url/);
	assert.doesNotMatch(markup, /rr-cfg-qdrant_1-apikey/);
});

test('a host without a keyring gets a plain note, never a broken picker', () => {
	const markup = drawForm(false);
	assert.match(markup, /Uses a Qdrant credential\. Choosing one is not available here\./);
	assert.doesNotMatch(markup, /rr-cfg-qdrant_1-apikey/);
});

test('a provider with no client or no project id provides no keyring: the same plain note', () => {
	/**
	 * Draws the node form under a provider given the api and project id.
	 *
	 * @param withApi - Whether the provider has a keyring seam (a connected client).
	 * @param projectId - The project id it is given.
	 * @returns The markup.
	 */
	const draw = (withApi: boolean, projectId: string): string =>
		renderToStaticMarkup(
			<CredentialsProvider api={withApi ? createMemoryCredentialsApi() : null} projectId={projectId}>
				<NodeConfigForm schema={SCHEMA} config={{}} onChange={noop} onSubmit={noop} nodeId="qdrant_1" />
			</CredentialsProvider>
		);
	// No client (disconnected), or a pipeline not yet named: nothing to pick through or keep picks under
	assert.match(draw(false, PIPE), /Choosing one is not available here\./);
	assert.match(draw(true, ''), /Choosing one is not available here\./);
	// Both present: the line itself
	assert.match(draw(true, PIPE), /Checking the Qdrant credential/);
});

test('a node without a credentials block has no credential line', () => {
	const markup = renderToStaticMarkup(<NodeConfigForm schema={{ properties: FIELDS }} config={{}} onChange={noop} onSubmit={noop} nodeId="qdrant_1" />);
	assert.doesNotMatch(markup, />Credential</);
	assert.match(markup, /id="rr-cfg-qdrant_1-apikey"/);
});

// =============================================================================
// THE ADD CREDENTIAL DIALOG
// =============================================================================

test("the Add dialog renders the credential's fields with the form's widgets, the secret as a password", () => {
	const markup = renderToStaticMarkup(
		<CredentialsProvider api={createMemoryCredentialsApi()} projectId={PIPE}>
			<AddCredentialDialog type="qdrant" fields={FIELDS} onCreated={noop} onClose={noop} />
		</CredentialsProvider>
	);
	assert.match(markup, /Add Qdrant credential/);
	// Name, with the keyring's rule as its hint, then the owner choice with Yours selected
	assert.match(markup, /id="rr-credential-name"/);
	assert.match(markup, /id="rr-credential-name-help"[^>]*>Letters, digits, - and _ only, up to 64 characters\.</);
	assert.match(markup, /aria-pressed="true"[^>]*>Yours</);
	assert.match(markup, /aria-pressed="false"[^>]*>Team</);
	assert.match(markup, /aria-pressed="false"[^>]*>Org</);
	// The credential's own fields, typed here and only here
	assert.match(markup, /<input[^>]*id="rr-cfg-credential-qdrant-url"[^>]*type="text"|<input[^>]*type="text"[^>]*id="rr-cfg-credential-qdrant-url"/);
	assert.match(markup, /<input[^>]*id="rr-cfg-credential-qdrant-apikey"[^>]*type="password"|<input[^>]*type="password"[^>]*id="rr-cfg-credential-qdrant-apikey"/);
	assert.match(markup, />Save</);
});

test('an Add dialog open on a line that becomes disabled starts no new save', () => {
	/**
	 * Draws the dialog over a line in the given state.
	 *
	 * @param disabled - Whether the line is disabled.
	 * @returns The markup.
	 */
	const draw = (disabled: boolean): string =>
		renderToStaticMarkup(
			<CredentialsProvider api={createMemoryCredentialsApi()} projectId={PIPE}>
				<AddCredentialDialog type="qdrant" fields={FIELDS} disabled={disabled} onCreated={noop} onClose={noop} />
			</CredentialsProvider>
		);
	assert.match(draw(false), /<button type="button">Save<\/button>/);
	assert.match(draw(true), /<button type="button" disabled="">Save<\/button>/);
});

test('the Add dialog says so when the fields are not resolved, and cannot save', () => {
	const markup = renderToStaticMarkup(
		<CredentialsProvider api={createMemoryCredentialsApi()} projectId={PIPE}>
			<AddCredentialDialog type="qdrant" fields={null} onCreated={noop} onClose={noop} />
		</CredentialsProvider>
	);
	assert.match(markup, /The fields of a Qdrant credential are not available here yet\./);
	assert.match(markup, /<button type="button" disabled="">Save<\/button>/);
});

test("the saved credential's test reads as passed, failed, or a neutral note when its type has no test", () => {
	// No test for the type: a status note that says it was saved, never the error banner
	const unavailable = renderToStaticMarkup(<CredentialTestView typeLabel="Qdrant" result={{ ok: false, available: false, message: 'Testing is not available for qdrant yet' }} />);
	assert.match(unavailable, /role="status"[^>]*>Saved\. Testing is not available for Qdrant yet\.</);
	assert.doesNotMatch(unavailable, /data-variant="error"|The test failed/);

	// A pass with the provider's words; a failure as an error with them
	assert.match(renderToStaticMarkup(<CredentialTestView typeLabel="Qdrant" result={{ ok: true, available: true, message: 'Reached it' }} />), /data-variant="success".*Reached it/);
	const failed = renderToStaticMarkup(<CredentialTestView typeLabel="Qdrant" result={{ ok: false, available: true, message: 'Unauthorized' }} />);
	assert.match(failed, /data-variant="error"[^>]*>The test failed: Unauthorized</);
});
