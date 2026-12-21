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

const identity = ShellIdentityContext as unknown as { _currentValue: unknown };

const MEMBER: ShareIdentity = {
	organization: { permissions: [], teams: [{ id: 't1', name: 'Team A', permissions: ['app.publish'], audience: '=team/t1' }] },
};

const CHAT: DesktopApp = { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', registryVersion: 3 };

afterEach(() => {
	mock.restoreAll();
	identity._currentValue = null;
	toastStore.clear();
});

/** Draws a card for `app` signed in as `who`, with its hover card open. */
function pointAt(app: DesktopApp, who: ShareIdentity | null) {
	identity._currentValue = who;
	const props: DesktopAppCardProps = { app, onLaunch: () => {}, adapter: {}, status: 'free', allowRemove: false };
	const card = shallow(DesktopAppCard as (p: DesktopAppCardProps) => React.ReactElement, props);
	(card.render().props as { onMouseEnter: () => void }).onMouseEnter();
	return { card, tree: card.render() };
}

const shareButton = (tree: React.ReactElement) => find(tree, (el) => el.type === Button && (el.props as { children?: unknown }).children === SHARE_COPY.button);

test('picking a team publishes once to its audience, unless the team already has the app, and toasts the outcome', async () => {
	for (const [pins, ok, sent, text] of [
		[[], true, 1, 'Shared Chat with Team A.'],
		[[], false, 1, "Couldn't share Chat with Team A."],
		[[{ audience: '=team/t1', version: 5 }], true, 0, 'Chat is already shared with Team A.'],
	] as const) {
		const publishApp = mock.fn(async () => {
			if (!ok) throw new Error('refused');
			return { publish: {} };
		});
		mock.method(ConnectionManager.getInstance(), 'getClient', () => ({ publishApp, whereApp: async () => pins }));
		const { card, tree } = pointAt(CHAT, MEMBER);
		(shareButton(tree)!.props as { onClick: () => void }).onClick();
		const props = find(card.render(), (el) => el.type === ShareMenu)!.props as ShareMenuProps;
		props.onShare(props.teams[0]);
		await new Promise((resolve) => setImmediate(resolve));
		assert.deepEqual(publishApp.mock.calls.map((call) => call.arguments), sent ? [['acme.chat', 3, '=team/t1']] : []);
		assert.equal(toastStore.get()?.text, text);
		mock.restoreAll();
	}
	assert.equal(shareButton(pointAt(CHAT, null).tree), undefined, 'signed out, nothing to share');
});
