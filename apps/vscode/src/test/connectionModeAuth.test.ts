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

import test from 'node:test';
import assert from 'node:assert/strict';
import { connectionModeRequiresApiKey, isCloudConnectionConfigured, credentialRefused, refusalDescribesDraft } from '../shared/util/connectionModeAuth';

test('cloud mode does not require a manual API key', () => {
	assert.equal(connectionModeRequiresApiKey('cloud'), false);
});

test('onprem mode requires a manual API key', () => {
	assert.equal(connectionModeRequiresApiKey('onprem'), true);
});

test('local mode does not require an API key', () => {
	assert.equal(connectionModeRequiresApiKey('local'), false);
});

test('unknown connection modes do not require an API key', () => {
	assert.equal(connectionModeRequiresApiKey('future-mode'), false);
});

test('cloud connection is configured when development uses cloud', () => {
	assert.equal(isCloudConnectionConfigured({
		development: { connectionMode: 'cloud' },
		deployment: { connectionMode: null },
	}), true);
});

test('cloud connection is configured when deployment uses cloud', () => {
	assert.equal(isCloudConnectionConfigured({
		development: { connectionMode: 'local' },
		deployment: { connectionMode: 'cloud' },
	}), true);
});

test('cloud connection is not configured for non-cloud modes', () => {
	for (const mode of ['local', 'service', 'docker', 'onprem'] as const) {
		assert.equal(isCloudConnectionConfigured({
			development: { connectionMode: mode },
			deployment: { connectionMode: null },
		}), false);
	}
});

// The loop above pins deployment to null, so it cannot catch a check that tests
// "deployment is set" instead of "deployment is cloud". This is the shape that would.
test('cloud connection is not configured when both groups are set but neither is cloud', () => {
	assert.equal(isCloudConnectionConfigured({
		development: { connectionMode: 'local' },
		deployment: { connectionMode: 'onprem' },
	}), false);
});

test('a credential is refused only while it is the one the server refused', () => {
	assert.equal(credentialRefused({ refused: 'rr_old', current: 'rr_old' }), true, 'the refused session is still the one presented');
	assert.equal(credentialRefused({ refused: 'rr_old', current: 'rr_new' }), false, 'a fresh sign-in replaced it');
	assert.equal(credentialRefused({ refused: 'rr_old', current: '' }), false, 'signed out');
	assert.equal(credentialRefused({ refused: '', current: 'rr_old' }), false, 'nothing was refused, or a connection succeeded since');
	assert.equal(credentialRefused({ refused: '', current: '' }), false, 'no credential and no refusal');
	assert.equal(credentialRefused({ refused: 'key-a', current: 'key-a' }), true, 'an API key the server refused, still saved');
	assert.equal(credentialRefused({ refused: 'key-a', current: 'key-b' }), false, 'a different API key saved since');
});

test('a refusal of the saved connection is shown only while the draft is that connection', () => {
	const saved = { connectionMode: 'onprem', hostUrl: 'https://one.example.test', apiKey: 'key-a', useCustomServer: false, cloudUrl: '' };

	assert.equal(refusalDescribesDraft(true, saved, { ...saved }), true, 'the draft is the saved connection');
	assert.equal(refusalDescribesDraft(false, saved, { ...saved }), false, 'nothing was refused');
	assert.equal(refusalDescribesDraft(true, undefined, { ...saved }), false, 'the saved settings are not loaded yet');

	// Direct Connect refused the key; the person picks Docker without saving
	assert.equal(refusalDescribesDraft(true, saved, { ...saved, connectionMode: 'docker' }), false, 'another mode was never tried');
	assert.equal(refusalDescribesDraft(true, saved, { ...saved, hostUrl: 'https://two.example.test' }), false, 'another server was never tried');
	assert.equal(refusalDescribesDraft(true, saved, { ...saved, apiKey: 'key-b' }), false, 'another key was never tried');
});

test('a field the mode does not read does not hide the refusal', () => {
	const docker = { connectionMode: 'docker', hostUrl: '', apiKey: '', useCustomServer: false, cloudUrl: '' };
	// A host address left over from a Direct Connect draft says nothing about the container, and neither does a
	// key: the container is presented its own
	assert.equal(refusalDescribesDraft(true, docker, { ...docker, hostUrl: 'https://left.over.test', apiKey: 'left-over' }), true);

	// Local and service present the group's key when it has one: a key typed in the Direct Connect panel and
	// kept by the switch back is a credential nobody has tried
	for (const mode of ['local', 'service']) {
		const savedGroup = { connectionMode: mode, hostUrl: '', apiKey: '', useCustomServer: false, cloudUrl: '' };
		assert.equal(refusalDescribesDraft(true, savedGroup, { ...savedGroup }), true, mode);
		assert.equal(refusalDescribesDraft(true, savedGroup, { ...savedGroup, apiKey: 'typed-elsewhere' }), false, mode);
		assert.equal(refusalDescribesDraft(true, savedGroup, { ...savedGroup, hostUrl: 'https://left.over.test' }), true, mode);
		const keyed = { ...savedGroup, apiKey: 'key-a' };
		assert.equal(refusalDescribesDraft(true, keyed, { ...keyed }), true, mode);
		assert.equal(refusalDescribesDraft(true, keyed, { ...keyed, apiKey: 'key-b' }), false, mode);
	}

	const cloud = { connectionMode: 'cloud', useCustomServer: false, cloudUrl: '' };
	assert.equal(refusalDescribesDraft(true, cloud, { ...cloud, cloudUrl: 'https://typed.not.used.test' }), true, 'the default server is still the one used');
	assert.equal(refusalDescribesDraft(true, cloud, { ...cloud, useCustomServer: true, cloudUrl: 'https://other.example.test' }), false, 'another cloud server was never tried');

	const custom = { connectionMode: 'cloud', useCustomServer: true, cloudUrl: 'https://one.example.test' };
	assert.equal(refusalDescribesDraft(true, custom, { ...custom }), true);
	assert.equal(refusalDescribesDraft(true, custom, { ...custom, cloudUrl: 'https://two.example.test' }), false);
});
