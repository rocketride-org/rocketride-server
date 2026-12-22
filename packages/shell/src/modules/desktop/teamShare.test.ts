// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for sharing a Desktop app (teamShare.ts): the lists a
 * person may share with, and when a tile offers the share row.
 * Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { canShare, shareTargets, type ShareIdentity } from './teamShare';
import type { DesktopApp } from './types';

const TEAM_A = { id: 't1', name: 'Team A', permissions: ['app.publish'], audience: '=team/server-made' };
const TEAM_B = { id: 't2', name: 'Team B', permissions: ['task.execute'] };
const TEAM_C = { id: 't3', name: 'Team C', permissions: ['app.publish'] };

const MEMBER: ShareIdentity = { organization: { id: 'o1', name: 'Acme', permissions: [], teams: [TEAM_C, TEAM_B, TEAM_A] } };
const ADMIN: ShareIdentity = { organization: { id: 'o1', name: 'Acme', permissions: ['org.admin'], defaultDevTeamId: 't2', teams: [TEAM_B, TEAM_A] } };

const CHAT: DesktopApp = { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', registryVersion: 3 };

test('an admin gets the workspace first, then all her teams in the workspace order; a member only teams where she holds app.publish', () => {
	assert.deepEqual(shareTargets(ADMIN), [
		{ id: 'org', name: 'Acme', audience: '=org/o1', everyone: true, isDefault: false },
		{ id: 't2', name: 'Team B', audience: '=team/t2', everyone: false, isDefault: true },
		{ id: 't1', name: 'Team A', audience: '=team/server-made', everyone: false, isDefault: false },
	]);
	assert.deepEqual(shareTargets(MEMBER).map((t) => t.name), ['Team C', 'Team A']);
	assert.deepEqual(shareTargets(null), []);
});

test('canShare: a published app with a list to share it with, never an agent', () => {
	assert.equal(canShare(CHAT, MEMBER), true);
	const cases: Array<[string, DesktopApp, ShareIdentity | null]> = [
		['signed out', CHAT, null],
		['built-in', { ...CHAT, registryVersion: undefined }, ADMIN],
		['dev overlay', { ...CHAT, dev: true }, ADMIN],
		['agent', { ...CHAT, kind: 'pipe', pipe: 'acme.helper', hostAppId: 'acme.chat' }, ADMIN],
		['nothing to share with', CHAT, { organization: { permissions: [], teams: [TEAM_B] } }],
	];
	for (const [why, app, who] of cases) assert.equal(canShare(app, who), false, why);
});
