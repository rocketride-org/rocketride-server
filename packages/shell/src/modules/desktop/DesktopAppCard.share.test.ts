// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for "Share with a team" on a Desktop tile
 * (DesktopAppCard.tsx with ShareMenu.tsx): the item shows only when the
 * app can be shared, and picking a team sends one publish and shows a
 * toast. Run via `./builder shell:test`.
 *
 * The runner has no DOM: the card is drawn by the shallow render, pointed
 * at through its root's mouse handler, and the menu's pick is called as the
 * menu would call it.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import type React from 'react';
import { Button } from '../../components/button/Button';
import { toastStore } from '../../components/toast/Toast';
import { ConnectionManager } from '../../connection/connection';
import { ShellIdentityContext } from '../../hooks/useAuthUser';
import { find, shallow } from '../../util/testShallow';
import { DesktopAppCard, type DesktopAppCardProps } from './DesktopAppCard';
import { ShareMenu, type ShareMenuProps } from './ShareMenu';
import { SHARE_COPY, type ShareIdentity } from './teamShare';
import type { DesktopApp } from './types';

// =============================================================================
// FIXTURES AND HELPERS
// =============================================================================

/** The identity context's value slot, which the shallow render's useContext reads. */
const identity = ShellIdentityContext as unknown as { _currentValue: unknown };

const MEMBER: ShareIdentity = {
	organization: { permissions: [], teams: [{ id: 't1', name: 'Team A', permissions: ['app.publish'], audience: '=team/t1' }] },
};

const CHAT: DesktopApp = { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', registryVersion: 3, categories: ['communication'] };

afterEach(() => {
	mock.restoreAll();
	identity._currentValue = null;
	toastStore.clear();
});

/**
 * Draws a card for `app`, signed in as `who`, with its hover card open.
 *
 * @param app - The tile's app.
 * @param who - The sign-in reply.
 * @param status - The app's subscription status.
 * @returns The handle and the drawn tree.
 */
function pointAt(app: DesktopApp, who: ShareIdentity | null, status = 'free') {
	identity._currentValue = who;
	const props: DesktopAppCardProps = { app, onLaunch: () => {}, adapter: {}, status, allowRemove: false };
	const card = shallow(DesktopAppCard as (p: DesktopAppCardProps) => React.ReactElement, props);
	const root = card.render();
	(root.props as { onMouseEnter: () => void }).onMouseEnter();
	return { card, tree: card.render() };
}

/**
 * The tile's "Share with a team" button, if drawn.
 *
 * @param tree - The card's tree.
 * @returns The button element.
 */
function shareButton(tree: React.ReactElement) {
	return find(tree, (el) => el.type === Button && (el.props as { children?: unknown }).children === SHARE_COPY.button);
}

/**
 * Opens the share menu and picks its first team.
 *
 * @param publishApp - The stubbed client call.
 */
async function shareWithFirstTeam(publishApp: (...args: unknown[]) => Promise<unknown>): Promise<void> {
	mock.method(ConnectionManager.getInstance(), 'getClient', () => ({ publishApp }));
	const { card, tree } = pointAt(CHAT, MEMBER);
	(shareButton(tree)!.props as { onClick: () => void }).onClick();
	const menu = find(card.render(), (el) => el.type === ShareMenu)!;
	const props = menu.props as ShareMenuProps;
	assert.equal(props.open, true);
	assert.deepEqual(props.teams, [{ id: 't1', name: 'Team A', audience: '=team/t1' }]);
	props.onShare(props.teams[0]);
	// The publish and its toast settle on later ticks
	await new Promise((resolve) => setImmediate(resolve));
}

// =============================================================================
// TESTS
// =============================================================================

test('the share button shows only when the app can be shared', () => {
	assert.ok(shareButton(pointAt(CHAT, MEMBER).tree));
	assert.equal(shareButton(pointAt(CHAT, null).tree), undefined);
	assert.equal(shareButton(pointAt({ ...CHAT, registryVersion: undefined }, MEMBER).tree), undefined);
	assert.equal(shareButton(pointAt({ ...CHAT, dev: true }, MEMBER).tree), undefined);
	assert.equal(shareButton(pointAt(CHAT, MEMBER, 'unsubscribed').tree), undefined);
	assert.equal(shareButton(pointAt(CHAT, { organization: { permissions: [], teams: [] } }).tree), undefined);
});

test('picking a team publishes once to that team and says so', async () => {
	const publishApp = mock.fn(async () => ({ publish: {} }));
	await shareWithFirstTeam(publishApp);
	assert.equal(publishApp.mock.callCount(), 1);
	assert.deepEqual(publishApp.mock.calls[0].arguments, ['acme.chat', 3, '=team/t1']);
	assert.equal(toastStore.get()?.text, 'Shared Chat with Team A.');
});

test('a refused share says it could not share', async () => {
	const publishApp = mock.fn(async () => {
		throw new Error('refused');
	});
	await shareWithFirstTeam(publishApp);
	assert.equal(publishApp.mock.callCount(), 1);
	assert.equal(toastStore.get()?.text, "Couldn't share Chat with Team A.");
});
