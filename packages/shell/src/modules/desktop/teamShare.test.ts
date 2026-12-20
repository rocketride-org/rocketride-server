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

// =============================================================================
// FIXTURES
// =============================================================================

const TEAM_A = { id: 't1', name: 'Team A', permissions: ['app.publish', 'task.execute'], audience: '=team/t1' };
const TEAM_B = { id: 't2', name: 'Team B', permissions: ['task.execute'] };
const TEAM_C = { id: 't3', name: 'Team C', permissions: ['app.publish'] };

/** A member on Team A (may publish), Team B (may not) and Team C (may publish, no audience given). */
const MEMBER: ShareIdentity = { organization: { permissions: [], teams: [TEAM_B, TEAM_C, TEAM_A] } };
/** An org admin on Team A and Team B. */
const ADMIN: ShareIdentity = { organization: { permissions: ['org.admin'], teams: [TEAM_B, TEAM_A] } };
/** A person on no team they may publish to. */
const NO_TEAMS: ShareIdentity = { organization: { permissions: [], teams: [TEAM_B] } };

/** A free published app. */
const CHAT: DesktopApp = { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', registryVersion: 3 };

// =============================================================================
// shareTeams
// =============================================================================

test('an admin gets all her teams, sorted by name', () => {
	assert.deepEqual(shareTeams(ADMIN), [
		{ id: 't1', name: 'Team A', audience: '=team/t1' },
		{ id: 't2', name: 'Team B', audience: '=team/t2' },
	]);
});

test('a member gets only the teams where she holds app.publish', () => {
	assert.deepEqual(shareTeams(MEMBER).map((t) => t.name), ['Team A', 'Team C']);
});

test('the audience is passed through, and =team/<id> only when it is absent', () => {
	const teams = shareTeams({ organization: { permissions: [], teams: [{ ...TEAM_A, audience: '=team/server-made' }, TEAM_C] } });
	assert.deepEqual(teams.map((t) => t.audience), ['=team/server-made', '=team/t3']);
});

test('no teams, no organization or no sign-in gives none', () => {
	assert.deepEqual(shareTeams({ organization: { permissions: [], teams: [] } }), []);
	assert.deepEqual(shareTeams({ organization: { permissions: ['org.admin'] } }), []);
	assert.deepEqual(shareTeams({ organization: null }), []);
	assert.deepEqual(shareTeams(null), []);
});

// =============================================================================
// canShare
// =============================================================================

test('a free published app with one team to share with can be shared', () => {
	assert.equal(canShare(CHAT, 'free', MEMBER), true);
	assert.equal(canShare(CHAT, undefined, ADMIN), true);
	assert.equal(canShare(CHAT, 'subscribed', MEMBER), true);
});

test('signed out, nothing can be shared', () => {
	assert.equal(canShare(CHAT, 'free', null), false);
	assert.equal(canShare(CHAT, 'free', undefined), false);
});

test('an app with no registry version (a built-in) cannot be shared', () => {
	assert.equal(canShare({ ...CHAT, registryVersion: undefined }, 'free', ADMIN), false);
});

test('a dev overlay cannot be shared', () => {
	assert.equal(canShare({ ...CHAT, dev: true }, 'free', ADMIN), false);
});

test('an agent cannot be shared', () => {
	assert.equal(canShare({ ...CHAT, kind: 'pipe', pipe: 'acme.helper', hostAppId: 'acme.chat' }, 'free', ADMIN), false);
});

test('a paid app the workspace does not hold cannot be shared', () => {
	for (const status of ['unsubscribed', 'canceled', 'past_due']) {
		assert.equal(canShare(CHAT, status, ADMIN), false, status);
	}
});

test('a person with no team she may publish to cannot share', () => {
	assert.equal(canShare(CHAT, 'free', NO_TEAMS), false);
});
