// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for sharing a Desktop app with a team (teamShare.ts): the
 * teams a person may share with, and when a tile offers the share item.
 * Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { canShare, shareTeams, type ShareIdentity } from './teamShare';
import type { DesktopApp } from './types';

const TEAM_A = { id: 't1', name: 'Team A', permissions: ['app.publish'], audience: '=team/server-made' };
const TEAM_B = { id: 't2', name: 'Team B', permissions: ['task.execute'] };
const TEAM_C = { id: 't3', name: 'Team C', permissions: ['app.publish'] };

const MEMBER: ShareIdentity = { organization: { permissions: [], teams: [TEAM_B, TEAM_C, TEAM_A] } };
const ADMIN: ShareIdentity = { organization: { permissions: ['org.admin'], teams: [TEAM_B, TEAM_A] } };

const CHAT: DesktopApp = { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', registryVersion: 3 };

test('an admin gets all her teams; a member only those where she holds app.publish; sorted by name; a server audience passes through, else =team/<id>', () => {
	assert.deepEqual(shareTeams(ADMIN), [
		{ id: 't1', name: 'Team A', audience: '=team/server-made' },
		{ id: 't2', name: 'Team B', audience: '=team/t2' },
	]);
	assert.deepEqual(shareTeams(MEMBER).map((t) => t.name), ['Team A', 'Team C']);
	assert.deepEqual(shareTeams({ organization: null }), []);
	assert.deepEqual(shareTeams(null), []);
});

test('canShare: a free or held published app, with a team to share with', () => {
	assert.equal(canShare(CHAT, 'free', MEMBER), true);
	assert.equal(canShare(CHAT, 'subscribed', MEMBER), true);
	const cases: Array<[string, DesktopApp, string, ShareIdentity | null]> = [
		['signed out', CHAT, 'free', null],
		['built-in', { ...CHAT, registryVersion: undefined }, 'free', ADMIN],
		['dev overlay', { ...CHAT, dev: true }, 'free', ADMIN],
		['agent', { ...CHAT, kind: 'pipe', pipe: 'acme.helper', hostAppId: 'acme.chat' }, 'free', ADMIN],
		['paid, not held', CHAT, 'past_due', ADMIN],
		['no team to publish to', CHAT, 'free', { organization: { permissions: [], teams: [TEAM_B] } }],
	];
	for (const [why, app, status, who] of cases) assert.equal(canShare(app, status, who), false, why);
});
