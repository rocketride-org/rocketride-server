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

// The scope-switch loss notice (F62): nothing when nothing is lost; the files and a Dismiss otherwise,
// laid out so a long unbroken path wraps inside the viewport and never pushes Dismiss off-screen.

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { SCOPE_LOSS_STYLES, ScopeLossNotice } from './ScopeLossNotice';

test('the notice draws nothing when nothing is lost', () => {
	assert.equal(renderToStaticMarkup(<ScopeLossNotice loss={null} onDismiss={() => undefined} />), '');
});

test('the notice names the files and offers Dismiss; a long unbroken path wraps and the notice stays inside the viewport (F62)', () => {
	const long = `apps/demo/${'x'.repeat(300)}.ts`;
	const html = renderToStaticMarkup(<ScopeLossNotice loss={{ paths: [long], parkFailed: false }} onDismiss={() => undefined} />);
	assert.match(html, /role="alert"/);
	assert.ok(html.includes(long), 'the path is named');
	assert.match(html, />Dismiss</);
	assert.match(html, /overflow-wrap:anywhere/, 'the message breaks long path segments');
	assert.match(html, /max-width:min\(560px, calc\(100vw - 32px\)\)/, 'the notice is never wider than the viewport');
	assert.equal(SCOPE_LOSS_STYLES.message.minWidth, 0, 'the message may shrink beside the button');
	assert.equal(SCOPE_LOSS_STYLES.action.flexShrink, 0, 'the Dismiss button keeps its place');
});

test('a tall notice never pushes Dismiss off screen: the notice is capped to the window height and the message scrolls inside it (F62)', () => {
	const many = Array.from({ length: 40 }, (_, i) => `apps/demo/${'y'.repeat(60)}-${i}.ts`);
	const html = renderToStaticMarkup(<ScopeLossNotice loss={{ paths: many, parkFailed: true }} onDismiss={() => undefined} />);
	assert.match(html, /max-height:calc\(100vh - 56px\)/, 'the notice is capped to the window height');
	assert.match(html, /max-height:max\(calc\(100vh - 120px\), 4\.5em\);overflow-y:auto/, 'the message scrolls inside it, never shorter than about three lines');
	assert.match(html, />Dismiss</, 'Dismiss is outside the scrolling message, beside it');
});

test('the scrolling message is a labelled region the keyboard can reach (F62)', () => {
	const html = renderToStaticMarkup(<ScopeLossNotice loss={{ paths: ['a.ts'], parkFailed: false }} onDismiss={() => undefined} />);
	assert.match(html, /role="region" aria-label="Unsaved files that could not be kept" tabindex="0"/);
});
