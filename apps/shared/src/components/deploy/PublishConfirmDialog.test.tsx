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
 * The Publish confirmation's check, drawn (mockup screen 8): a line per
 * connection with "ok" or the reason, "Choose another…" where the host can
 * open the node, "Provide…" for an admin of the audience's level, and the
 * warning; a refusal shows the server's sentence.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ConnectionUse } from 'rocketride';

import { installConnectionStandIns } from '../../tools/pipelines/connectionStandIns.testkit';
import { PublishCheckSection, PublishConfirmDialog } from './PublishConfirmDialog';
import { audienceOf, publishCheckOf, refusedCheck } from './publishCheck';

installConnectionStandIns();

/** A use of the Sales DB connection by a MySQL node. */
const SALES: ConnectionUse = { node: 'db_1', title: 'Orders', provider: 'rocketride.mysql', type: 'mysql', label: 'MySQL', name: 'Sales DB', settings: {}, platformNode: true };
/** A use of the Claude connection. */
const CLAUDE: ConnectionUse = { node: 'llm_1', title: 'Claude', provider: 'rocketride.llm_anthropic', type: 'anthropic', label: 'Anthropic', name: 'Claude', settings: {}, platformNode: true };

/** Development, as the screens address it. */
const DEVELOPMENT = audienceOf('=team/t-dev', 'Development');

/** One provided, one nobody provides. */
const ONE_MISSING = publishCheckOf({ uses: [CLAUDE, SALES], unavailable: [{ ...SALES, reason: 'name_not_found' }] });

test('each line names the connection and its type; a provided one reads ok, a missing one says why, and the warning counts it', () => {
	const html = renderToStaticMarkup(<PublishCheckSection check={ONE_MISSING} audience={DEVELOPMENT} canProvide={false} />);
	assert.match(html, /<b>Claude<\/b> · Anthropic<span[^>]*>Provided for Development\.<\/span>/);
	assert.match(html, /<span data-variant="success">ok<\/span>/);
	assert.match(html, /<b>Sales DB<\/b> · MySQL<span[^>]*>Nobody provides this for Development\./);
	assert.match(html, /data-variant="warning">1 connection is not available to Development\./);
});

test('Choose another is offered only when the host can open the node', () => {
	const without = renderToStaticMarkup(<PublishCheckSection check={ONE_MISSING} audience={DEVELOPMENT} canProvide={false} />);
	assert.doesNotMatch(without, /Choose another/);
	const opened: string[] = [];
	const withIt = renderToStaticMarkup(<PublishCheckSection check={ONE_MISSING} audience={DEVELOPMENT} canProvide={false} onChooseAnother={(use) => opened.push(use.node)} />);
	assert.equal((withIt.match(/Choose another…/g) ?? []).length, 1);
});

test('a node only the published version has: no Choose another, and one sentence saying to edit the pipeline and publish a new version', () => {
	const props = { check: ONE_MISSING, audience: DEVELOPMENT, canProvide: false, onChooseAnother: () => undefined, hasNode: (use: ConnectionUse) => use.node !== 'db_1' };
	const html = renderToStaticMarkup(<PublishCheckSection {...props} />);
	assert.doesNotMatch(html, /Choose another/);
	assert.equal((html.match(/This node is in this published version only\. Edit the pipeline and publish a new version to change it\./g) ?? []).length, 1);
	// A node the pipeline still has: offered as before
	const kept = renderToStaticMarkup(<PublishCheckSection {...props} hasNode={() => true} />);
	assert.equal((kept.match(/Choose another…/g) ?? []).length, 1);
	assert.doesNotMatch(kept, /published version only/);
});

test("Provide is offered to an admin of the audience's level only", () => {
	const admin = renderToStaticMarkup(<PublishCheckSection check={ONE_MISSING} audience={DEVELOPMENT} canProvide onProvide={() => undefined} />);
	assert.match(admin, />Provide Sales DB for Development…<\/button>/);
	const member = renderToStaticMarkup(<PublishCheckSection check={ONE_MISSING} audience={DEVELOPMENT} canProvide={false} onProvide={() => undefined} />);
	assert.doesNotMatch(member, />Provide /);
});

test("a refusal shows the server's sentence and nothing else", () => {
	const html = renderToStaticMarkup(<PublishCheckSection check={refusedCheck(new Error('You may not publish to Development.'))} audience={DEVELOPMENT} canProvide />);
	assert.match(html, /You may not publish to Development\./);
	assert.doesNotMatch(html, /Provided for|connection is not available/);
});

test('nothing recorded: the note alone', () => {
	const html = renderToStaticMarkup(<PublishCheckSection check={publishCheckOf({})} audience={DEVELOPMENT} canProvide />);
	assert.match(html, /What this version uses was not recorded\./);
	assert.doesNotMatch(html, /data-variant/);
});

test('the dialog checks while it opens, and Publish is available meanwhile', () => {
	const check = { uses: () => new Promise<never>(() => undefined) };
	const html = renderToStaticMarkup(<PublishConfirmDialog title="Publish v5 to Development?" message="Points Development at v5." version={5} target="=team/t-dev" label="Development" check={check} onConfirm={() => undefined} onCancel={() => undefined} />);
	assert.match(html, /Checking the connections this version uses…/);
	assert.match(html, /<button[^>]*>Publish<\/button>/);
	assert.doesNotMatch(html, /<button[^>]*disabled=""[^>]*>Publish<\/button>/);
});

test('without a check the dialog is the plain confirmation', () => {
	const html = renderToStaticMarkup(<PublishConfirmDialog title="Roll Development back to v4?" message="Repoints Development." confirmLabel="Rollback" version={4} target="=team/t-dev" label="Development" onConfirm={() => undefined} onCancel={() => undefined} />);
	assert.doesNotMatch(html, /Checking|connection/);
	assert.match(html, /<button[^>]*>Rollback<\/button>/);
});
