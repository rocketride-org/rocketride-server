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
import test from 'node:test';
import { SETTINGS_LINK_KEY, holdSettingsLink, splitSettingsLink, takeSettingsLink } from './settingsLink';
import type { SettingsLinkWindow } from './settingsLink';

/** What a server's TASK_AUTH_REQUIRED authUrl carries (types.connections_url). */
const AUTH_QUERY = '?appid=rocketride.pipeBuilder&settings=agent-connections%3Aagent%3Adev%253AdocBrain';

/** A stand-in window: a URL, a history that records its rewrites, and a session store. */
function fakeWindow(search: string, hash = ''): SettingsLinkWindow & { urls: string[]; store: Map<string, string> } {
	const store = new Map<string, string>();
	const urls: string[] = [];
	const win = {
		urls,
		store,
		location: { pathname: '/', search, hash },
		history: {
			state: { appId: 'rocketride.pipeBuilder' } as unknown,
			replaceState(data: unknown, _unused: string, url?: string) {
				win.history.state = data;
				urls.push(url ?? '');
				// The address bar follows the rewrite
				const at = (url ?? '').indexOf('?');
				const hashAt = (url ?? '').indexOf('#');
				win.location.search = at < 0 ? '' : (url ?? '').slice(at, hashAt < 0 ? undefined : hashAt);
			},
		},
		sessionStorage: {
			getItem: (key: string) => store.get(key) ?? null,
			setItem: (key: string, value: string) => void store.set(key, value),
			removeItem: (key: string) => void store.delete(key),
		},
	};
	return win;
}

test('the link names the section, decoded once, and leaves the rest of the query', () => {
	assert.deepEqual(splitSettingsLink(AUTH_QUERY), { section: 'agent-connections:agent:dev%3AdocBrain', search: '?appid=rocketride.pipeBuilder' });
	assert.deepEqual(splitSettingsLink('?settings=account:profile'), { section: 'account:profile', search: '' });
});

test('a query without the link is left exactly as it was', () => {
	assert.deepEqual(splitSettingsLink('?appid=rocketride.home&pipe=acme.bot'), { section: null, search: '?appid=rocketride.home&pipe=acme.bot' });
	assert.deepEqual(splitSettingsLink(''), { section: null, search: '' });
});

test('an empty link names no section but still comes off the query', () => {
	assert.deepEqual(splitSettingsLink('?settings=&appid=x'), { section: null, search: '?appid=x' });
	assert.deepEqual(splitSettingsLink('?settings=%20%20'), { section: null, search: '' });
});

test('holding moves the link off the address bar into the session, keeping state and fragment', () => {
	const win = fakeWindow(AUTH_QUERY, '#top');

	holdSettingsLink(win);

	assert.deepEqual(win.urls, ['/?appid=rocketride.pipeBuilder#top']);
	assert.deepEqual(win.history.state, { appId: 'rocketride.pipeBuilder' });
	assert.equal(win.store.get(SETTINGS_LINK_KEY), 'agent-connections:agent:dev%3AdocBrain');
});

test('holding a URL without the link touches nothing', () => {
	const win = fakeWindow('?appid=rocketride.home');

	holdSettingsLink(win);

	assert.deepEqual(win.urls, []);
	assert.equal(win.store.size, 0);
});

test('the overlay takes the held link once, past a sign-in that dropped the query', () => {
	// Boot holds it; the OAuth return lands on the origin root with no query
	const win = fakeWindow(AUTH_QUERY);
	holdSettingsLink(win);
	win.location.search = '?code=abc';

	assert.equal(takeSettingsLink(win), 'agent-connections:agent:dev%3AdocBrain');
	assert.equal(takeSettingsLink(win), null);
});

test('taking finds a link still on the address bar, and strips it', () => {
	const win = fakeWindow('?settings=account%3Aprofile');

	assert.equal(takeSettingsLink(win), 'account:profile');
	assert.deepEqual(win.urls, ['/']);
	assert.equal(win.store.size, 0);
});

test('no storage, no deep link, and nothing throws', () => {
	const win = fakeWindow('?settings=environment');
	win.sessionStorage = {
		getItem: () => {
			throw new Error('denied');
		},
		setItem: () => {
			throw new Error('denied');
		},
		removeItem: () => {
			throw new Error('denied');
		},
	};

	assert.equal(takeSettingsLink(win), null);
	assert.deepEqual(win.urls, ['/']);
});
