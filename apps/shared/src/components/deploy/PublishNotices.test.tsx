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
 * A publish's conversion notices on their way to the deploy panel: the host's
 * outcome from the reply (never throwing once the publish succeeded), the
 * panel's messages from that outcome, and the banner that shows them.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { publishOutcomeOf } from '../../ops/pipelineOps';
import { PublishNotices, publishNoticesOf } from './PublishNotices';

const SEALED = 'Vectors had sealed settings from an earlier version (required: cloud.apikey); enter them again in the node';

test('a reply with notices reaches the banner, each message as text', () => {
	const outcome = publishOutcomeOf([{ id: 'vec_1', message: SEALED }, { message: 'the component had no name' }]);
	const notices = publishNoticesOf(outcome);

	assert.deepEqual(notices, [SEALED, 'the component had no name']);
	const html = renderToStaticMarkup(<PublishNotices notices={notices} onDismiss={() => {}} />);
	assert.match(html, /required: cloud\.apikey/);
	assert.match(html, /the component had no name/);
	assert.match(html, /Dismiss/);
});

test('no notices, an absent or empty conversion, or a host that answers nothing: no banner', () => {
	for (const outcome of [publishOutcomeOf(undefined), publishOutcomeOf([]), {}, undefined]) {
		const notices = publishNoticesOf(outcome);
		assert.deepEqual(notices, []);
		assert.equal(renderToStaticMarkup(<PublishNotices notices={notices} onDismiss={() => {}} />), '');
	}
});

test('a conversion that is not a list of notices never throws: it counts as none, and a bad entry is passed over', () => {
	for (const conversion of [{ message: SEALED }, 'text', 7, true, null]) {
		assert.deepEqual(publishOutcomeOf(conversion), {});
	}
	assert.deepEqual(publishOutcomeOf([null, 'text', { id: 3, message: 'kept' }, { message: 5 }]), { conversion: [{ message: 'kept' }] });
});
