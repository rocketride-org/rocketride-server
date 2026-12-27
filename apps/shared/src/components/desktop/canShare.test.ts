// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for canShare.ts: when a Desktop tile offers the share row.
 * The lists themselves are the shell's shareTargets (its own suite).
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import type { ShareIdentity } from 'shell';
import { canShare } from './canShare';
import type { DesktopApp } from './types';

const TEAM_A = { id: 't1', name: 'Team A', permissions: ['app.publish'], audience: '=team/server-made' };
const TEAM_B = { id: 't2', name: 'Team B', permissions: ['task.execute'] };
const TEAM_C = { id: 't3', name: 'Team C', permissions: ['app.publish'] };

const MEMBER: ShareIdentity = { organization: { id: 'o1', name: 'Acme', permissions: [], teams: [TEAM_C, TEAM_B, TEAM_A] } };
const ADMIN: ShareIdentity = { organization: { id: 'o1', name: 'Acme', permissions: ['org.admin'], defaultDevTeamId: 't2', teams: [TEAM_B, TEAM_A] } };

const CHAT: DesktopApp = { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', registryVersion: 3 };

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
