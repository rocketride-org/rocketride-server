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

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Documents } from 'shell';
import type { WorkspaceBinding } from 'shell';
import { documentsBinding, isWritable } from './workspace';
import type { WorkspaceScope } from './workspace';

const TEAM_A: WorkspaceScope = { kind: 'team', teamId: 'a' };
const TEAM_B: WorkspaceScope = { kind: 'team', teamId: 'b' };
const USER: WorkspaceScope = { kind: 'user' };

test("a team switch keeps each team's tabs in that team: another team opens without them, the team gets its unsaved pipeline back, and the user scope keeps the tabs it saved before", async () => {
	// step: the shell's appState, which every team shares
	let appState: Record<string, unknown> = {};
	const updateAppState: WorkspaceBinding['updateAppState'] = (update) => {
		appState = update(appState);
	};
	const open = (scope: WorkspaceScope): Documents => new Documents(null, documentsBinding(scope, { appState, updateAppState }));
	const PIPE = 'chat.pipe';
	const moved = { components: [{ id: 'moved' }] };

	const user = open(USER);
	await user.openDocument('saved-before.pipe');
	user.destroy();

	const a = open(TEAM_A);
	await a.openDocument(PIPE);
	a.updateContent(PIPE, moved);
	a.destroy();

	const b = open(TEAM_B);
	assert.equal(b.getDocument(PIPE), undefined, "team B does not show team A's pipeline");
	assert.equal(b.getDocument('saved-before.pipe'), undefined, "team B does not show the user scope's tabs");
	b.destroy();

	const back = open(TEAM_A);
	assert.deepEqual({ dirty: back.getDocument(PIPE)?.dirty, content: back.getDocument(PIPE)?.content }, { dirty: true, content: moved }, 'team A gets its unsaved pipeline back');
	back.destroy();

	assert.notEqual(open(USER).getDocument('saved-before.pipe'), undefined, 'the user scope keeps its tabs');
});

test("a '.' or '..' name is refused at any depth, as the Explorer's rename and create can type one", () => {
	assert.equal(isWritable('pipelines/foo/..'), false);
	assert.equal(isWritable('pipelines/foo/.'), false);
	assert.equal(isWritable('pipelines/foo/a.pipe'), true);
});
