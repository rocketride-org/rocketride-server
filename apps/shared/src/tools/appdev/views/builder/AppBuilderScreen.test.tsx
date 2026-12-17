// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// The App Builder screen with and without `previewOnly` (Rocket Builder's Builder mode): with it, only the
// preview panel (its toolbar and frame) is drawn, never the DESIGN | PACKAGE | DEPLOY strip, the
// Preview | Components row, the console or the console's toolbar toggle; without it, everything is drawn as
// before. The preview frame sits under the same chain of elements either way, so a mode switch keeps it.

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import type { AppSummary, IAppBuilderHost } from '../../types';

const load = createRequire(__filename);

// step: the shell test stub does not serve TabControl; a stand-in that draws the strip's labels and its
// trailing slot lets the Coder-mode render show the strip. Set on the stub module itself, which the
// screen's named import reads at render time.
const shellStub = load('shell') as Record<string, unknown>;
// step: the Package view's modules call style helpers at load (commonStyles.listRow(false)); the stub's
// fragments are plain objects, so here every fragment is a helper that returns an empty, spreadable style
shellStub.commonStyles = new Proxy({}, { get: () => () => ({}) });
shellStub.TabControl =({ menu, trailing }: { menu: { entries: Array<{ id: string; label: string }> }; trailing?: React.ReactNode }) =>
	React.createElement(
		'div',
		{ 'data-tabcontrol': 'true' },
		menu.entries.map((entry) => React.createElement('span', { key: entry.id }, entry.label)),
		trailing,
	);

// step: the screen loads only after the stand-ins above are in place; a static import would load it first
const { AppBuilderScreen } = load('./AppBuilderScreen') as typeof import('./AppBuilderScreen');

/** The app the screen shows. */
const APP: AppSummary = { id: 'acme.brandy', moduleId: 'acme_brandy', name: 'Brandy', version: '1.2.3', status: 'local' };

/** The host's preview slot: a marker the assertions find. */
const PREVIEW = <i data-preview-marker="1" />;

/**
 * A host whose prefs hold the given stage, and which counts its pref writes.
 *
 * @param stage - The stored stage, or undefined for a builder that never chose one.
 * @returns The host and its write log.
 */
function hostWith(stage?: string): { host: IAppBuilderHost; writes: Array<[string, unknown]> } {
	const writes: Array<[string, unknown]> = [];
	const host: IAppBuilderHost = {
		capabilities: { hasNativeFiles: false, canDebug: false, hasReviewLadder: false },
		getPref: (key: string) => (key === 'stage' ? stage : undefined),
		setPref: (key: string, value: unknown) => {
			writes.push([key, value]);
		},
	} as IAppBuilderHost;
	return { host, writes };
}

/**
 * Renders the screen.
 *
 * @param previewOnly - The prop under test; undefined leaves it out, as VS Code does.
 * @param stage - The stored stage.
 * @returns The markup and the host's pref writes.
 */
function render(previewOnly: boolean | undefined, stage = 'design'): { html: string; writes: Array<[string, unknown]> } {
	const { host, writes } = hostWith(stage);
	const html = renderToStaticMarkup(<AppBuilderScreen host={host} app={APP} previewPane={PREVIEW} previewOnly={previewOnly} />);
	return { html, writes };
}

/**
 * The opening tags (attributes included) of every element that encloses the preview marker, outermost first.
 *
 * @param html - Static markup.
 * @returns The chain of enclosing opening tags.
 */
function enclosingTags(html: string): string[] {
	const at = html.indexOf('<i data-preview-marker');
	assert.ok(at >= 0, 'the preview is drawn');
	const stack: string[] = [];
	const voids = new Set(['input', 'img', 'br', 'hr', 'meta', 'link']);
	for (const match of html.slice(0, at).matchAll(/<(\/?)([a-zA-Z0-9]+)([^>]*)>/g)) {
		const [whole, closing, tag] = match;
		if (closing) stack.pop();
		else if (!voids.has(tag.toLowerCase()) && !whole.endsWith('/>')) stack.push(whole);
	}
	return stack;
}

test('without previewOnly the screen draws the strip, the Preview | Components row, the preview with its console toggle, and the console', () => {
	const { html } = render(undefined);
	assert.match(html, /data-tabcontrol/, 'the DESIGN | PACKAGE | DEPLOY strip');
	assert.match(html, />Design<\/span><span>Package<\/span><span>Deploy</, 'the strip names its three views');
	assert.ok(html.includes('acme.brandy · v1.2.3'), 'the slug and version beside the strip');
	assert.match(html, />Preview<\/button>/, 'the Preview pill');
	assert.match(html, />Components<\/button>/, 'the Components pill');
	assert.match(html, /aria-label="Console"/, 'the console toggle on the preview toolbar');
	assert.match(html, />Console<\/span>/, 'the console docked under the preview');
	assert.match(html, /data-preview-marker/, 'the preview frame');
	assert.match(html, />Fit<\/button>/, 'the preview toolbar');
});

test('previewOnly draws the preview panel alone: no strip, no slug or version, no pills, no console, no console toggle', () => {
	const { html } = render(true);
	assert.doesNotMatch(html, /data-tabcontrol/, 'no DESIGN | PACKAGE | DEPLOY strip');
	assert.ok(!html.includes('acme.brandy'), 'no slug or version');
	assert.doesNotMatch(html, />Preview<\/button>/, 'no Preview pill');
	assert.doesNotMatch(html, />Components<\/button>/, 'no Components pill');
	assert.doesNotMatch(html, />Console<\/span>/, 'no console, though the stored preview prefs leave it open');
	assert.doesNotMatch(html, /aria-label="Console"/, 'no console toggle: it would show nothing');
	assert.match(html, /data-preview-marker/, 'the preview frame');
	for (const control of ['Fit', 'Zoom']) assert.match(html, new RegExp(`>${control}</button>`), `the toolbar keeps ${control}`);
	assert.match(html, /aria-label="Preview zoom percent"/, 'the toolbar keeps the zoom slider');
	assert.match(html, /title="Preview options"/, 'the toolbar keeps the settings gear');
});

test('previewOnly shows the preview whatever stage Coder mode left selected, and writes no stage', () => {
	for (const stage of ['package', 'deploy']) {
		const { html, writes } = render(true, stage);
		assert.match(html, /data-preview-marker/, `the preview, over a stored '${stage}'`);
		assert.deepEqual(writes, [], `the stored '${stage}' is left as Coder mode set it`);
	}
});

test('the preview frame sits under the same chain of elements with and without previewOnly', () => {
	const coder = enclosingTags(render(false).html);
	const builder = enclosingTags(render(true).html);
	assert.deepEqual(builder, coder);
});
