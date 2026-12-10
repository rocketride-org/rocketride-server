// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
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

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { shouldShowCloudPrompt, type CloudPromptVisibilityInput } from './cloudPromptVisibility';

const visibleBaseline: CloudPromptVisibilityInput = {
	isConnected: true,
	isReadonly: false,
	isLocked: false,
	isFlowReady: true,
	nodeCount: 1,
	hasCloudSetupHandler: true,
	hasDismissHandler: true,
	hasDismissForeverHandler: true,
	cloudConnectionConfigured: false,
	cloudPromptDismissed: false,
};

test('shows the Cloud canvas prompt only when every visibility requirement is met', () => {
	assert.equal(shouldShowCloudPrompt(visibleBaseline), true);

	// `cloudPromptDismissed` collapses both dismissal kinds: ProjectView ORs the
	// per-session flag with the persisted `cloudCanvasPromptDismissed` preference.
	// Which kind set it is decided there, not here.
	const hidden: Array<[string, Partial<CloudPromptVisibilityInput>]> = [
		['disconnected', { isConnected: false }],
		['readonly canvas', { isReadonly: true }],
		['locked canvas', { isLocked: true }],
		['empty canvas (avoids onboarding collisions)', { nodeCount: 0 }],
		['flow not ready', { isFlowReady: false }],
		['Cloud connection configured', { cloudConnectionConfigured: true }],
		['dismissed', { cloudPromptDismissed: true }],
		['no Cloud setup handler', { hasCloudSetupHandler: false }],
		['no dismiss handler', { hasDismissHandler: false }],
		['no dismiss-forever handler', { hasDismissForeverHandler: false }],
	];
	for (const [name, change] of hidden) {
		assert.equal(shouldShowCloudPrompt({ ...visibleBaseline, ...change }), false, name);
	}
});
