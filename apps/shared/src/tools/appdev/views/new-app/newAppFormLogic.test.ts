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


// Unit tests: the New App form's Developer ID row, id shape, and Create gate.
// Run via `shared:test` (node --import tsx --test), matching the package convention.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { canCreateApp, developerIdRow } from './NewAppForm';
import type { ICreateState } from './NewAppForm';
import type { NewAppIdentity } from '../../types';

/** An identity snapshot with overrides. */
function identity(over: Partial<NewAppIdentity>): NewAppIdentity {
	return { developerId: '', source: 'default', workspaceOpen: true, existingFolders: [], ...over };
}

/** A Create state that would allow Create, with overrides. */
function ready(over: Partial<ICreateState>): ICreateState {
	return { nameValid: true, collision: false, displayName: 'Hello', workspaceOpen: true, creating: false, ...over };
}

test('row: missing (the sentence that points at the developer-id gate, no form) when the org is known to have no id', () => {
	assert.equal(developerIdRow(identity({ developerIdMissing: true })), 'missing');
});

test('row: chip when the org has an id', () => {
	assert.equal(developerIdRow(identity({ developerId: 'acme', source: 'organization' })), 'chip');
});

test('row: chip when the host does not know the org has none (disconnected)', () => {
	assert.equal(developerIdRow(identity({})), 'chip');
});

test('row: unconfirmed when the lookup failed', () => {
	assert.equal(developerIdRow(identity({ lookupFailed: true })), 'unconfirmed');
	assert.equal(developerIdRow(identity({ lookupFailed: true, developerIdMissing: true })), 'unconfirmed');
});

test('create: allowed when the name, the folder and the workspace are ready', () => {
	// The Developer ID field is not part of the state: the files carry the slug only.
	assert.equal(canCreateApp(ready({})), true);
});

test('create: blocked by an invalid name, a folder collision, an empty display name, no workspace or a create in flight', () => {
	for (const over of [{ nameValid: false }, { collision: true }, { displayName: '  ' }, { workspaceOpen: false }, { creating: true }] as Partial<ICreateState>[]) {
		assert.equal(canCreateApp(ready(over)), false, JSON.stringify(over));
	}
});
