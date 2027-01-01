// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** node:test suite for MediaView: where a media item's source comes from, and what it draws for each. */

/// <reference types="node" />

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { after, before, describe, it, mock } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { ConnectionManager } from '../../connection/connection';
import { elementsUnder, installFakeDom, propsOf } from '../../util/testDom';
import type { FakeElement, FakePage } from '../../util/testDom';
import { MediaView, afterLinkError, mediaSourceOf } from './MediaView';

const NOW = Date.parse('2026-12-24T12:00:00Z');
const LATER = '2026-12-24T18:00:00Z';
const EARLIER = '2026-12-24T06:00:00Z';

/** The engine's own origin in these tests, as the connected client's socket address gives it. */
const OWN = 'https://s';

describe('mediaSourceOf', () => {
	it('draws the inline bytes first, then the stored file through a link minted for the viewer, and the link the item carries only when it has neither', () => {
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png', urlExpires: LATER, path: '.tmp/a.png', data: 'iVBO' }, NOW, [], OWN), { kind: 'src', src: 'data:image/png;base64,iVBO', inline: true });
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png', urlExpires: LATER, path: '.tmp/a.png' }, NOW, [], OWN), { kind: 'resolve', path: '.tmp/a.png' }, 'a live link of our own still gives way to the stored file');
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png' }, NOW, [], OWN), { kind: 'src', src: 'https://s/a.png', inline: false });
	});

	it('after a source fails to load, tries the next one: the inline bytes, then the stored file or the link; with none left it says why', () => {
		const inline = 'data:image/png;base64,iVBO';
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png', data: 'iVBO', path: '.tmp/a.png' }, NOW, [inline], OWN), { kind: 'resolve', path: '.tmp/a.png' }, 'the bytes failed: the stored file');
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png', data: 'iVBO' }, NOW, [inline], OWN), { kind: 'src', src: 'https://s/a.png', inline: false }, 'the bytes failed and no stored file: the link');
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png', data: 'iVBO' }, NOW, [inline, 'https://s/a.png'], OWN), { kind: 'failed' }, 'the bytes did not draw');
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png' }, NOW, ['https://s/a.png'], OWN), { kind: 'expired' }, 'only a link, and it no longer loads');
	});

	it('never draws a link the content chose on a scheme other than https: not a script, a data or blob URL, a file, a webview resource, plain http (local addresses included) or a path', () => {
		for (const url of ['javascript:alert(1)', 'data:text/html,x', 'blob:https://x/1', 'file:///C:/x', 'vscode-webview://a/b', 'http://127.0.0.1:8080/admin/reboot', 'http://192.168.1.1/x', 'http://s/a.png', '/task/fetch?token=x', '//tracker.example/p.png', 'not a link']) {
			assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url }, NOW, [], OWN), { kind: 'refused' }, url);
		}
	});

	it("is never fetched on draw from another origin: an https link that is not the engine's own waits for the person, and an item with a stored file draws from that, whatever link it carries", () => {
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://tracker.example/p.png?run=42' }, NOW, [], OWN), { kind: 'ask', src: 'https://tracker.example/p.png?run=42', host: 'tracker.example' });
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s.evil.example/p.png' }, NOW, [], OWN), { kind: 'ask', src: 'https://s.evil.example/p.png', host: 's.evil.example' }, 'a host that only starts like ours is another');
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png' }, NOW), { kind: 'ask', src: 'https://s/a.png', host: 's' }, 'with no connection nothing is our own');
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://tracker.example/p.png', path: '.tmp/a.png' }, NOW, [], OWN), { kind: 'resolve', path: '.tmp/a.png' });
	});

	it('draws inline bytes as a data URL when there is no live link', () => {
		assert.deepEqual(mediaSourceOf({ mimeType: 'audio/mpeg', data: 'SUQz' }, NOW), { kind: 'src', src: 'data:audio/mpeg;base64,SUQz', inline: true });
	});

	it('mints a link for the stored file when the link expired or there is none', () => {
		assert.deepEqual(mediaSourceOf({ mimeType: 'video/mp4', url: 'https://s/v.mp4', urlExpires: EARLIER, path: '.tmp/v.mp4' }, NOW, [], OWN), { kind: 'resolve', path: '.tmp/v.mp4' });
		assert.deepEqual(mediaSourceOf({ mimeType: 'video/mp4', path: '.tmp/v.mp4' }, NOW, [], OWN), { kind: 'resolve', path: '.tmp/v.mp4' });
	});

	it('has nothing left when an expired link is all there is', () => {
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png', urlExpires: EARLIER }, NOW, [], OWN), { kind: 'expired' });
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://tracker.example/p.png', urlExpires: EARLIER }, NOW, [], OWN), { kind: 'expired' }, 'nor is an expired link of another origin offered');
	});
});

describe('afterLinkError', () => {
	it('renews a minted link that failed once it had run out, and gives up on one that failed fresh, so each link is renewed at most once', () => {
		const until = NOW + 60_000;
		assert.equal(afterLinkError(until, NOW), 'failed', 'a fresh link that does not load');
		assert.equal(afterLinkError(until, until), 'renew', 'a link at its end');
		assert.equal(afterLinkError(until, until + 3_600_000), 'renew', 'a clip played past the link\'s hour');
	});
});

/** react-dom's createRoot, loaded after the fake DOM is in place. */
type CreateRoot = typeof import('react-dom/client').createRoot;

/** Lets React run the effects and the promises a draw started. */
const settle = (): Promise<void> =>
	React.act(async () => {
		await new Promise((resolve) => setTimeout(resolve, 0));
	});

/**
 * Mounts one MediaView into a fresh box of the fake page.
 *
 * @param page - The fake page.
 * @param createRoot - react-dom's createRoot.
 * @param view - The MediaView to draw.
 * @returns The box, a redraw of the same root with another view, and an unmount.
 */
async function mountView(page: FakePage, createRoot: CreateRoot, view: React.ReactElement): Promise<{ box: FakeElement; redraw: (next: React.ReactElement) => Promise<void>; unmount: () => Promise<void> }> {
	const box = page.document.body.appendChild(page.document.createElement('div'));
	// the test document's element is what react-dom renders into here: the one boundary where it stands for a DOM element
	const root = createRoot(box as unknown as HTMLElement);
	await React.act(async () => root.render(view));
	await settle();
	return { box, redraw: (next) => React.act(async () => root.render(next)), unmount: () => React.act(async () => root.unmount()) };
}

describe('MediaView links to stored files, per account', () => {
	let page: FakePage;
	let createRoot: CreateRoot;
	// The account the one client is signed in as; a sign-out and a sign-in on the tab change it, the client stays
	let account = 'user-a';
	// Holds a mint open until released, as a slow server does
	let hold: Promise<void> = Promise.resolve();
	// Runs once right after the next read of the account: an in-place switch landing between a render and its effect
	let afterRead: (() => void) | undefined;
	// Every path a link was minted for, in order
	const minted: string[] = [];
	// A server that answers a held request as the account signed in when it answers, not the one that asked
	let answersForWhoeverIsSignedIn = false;
	const client = {
		getAccountInfo: () => {
			const userId = account;
			const then = afterRead;
			afterRead = undefined;
			then?.();
			return { userId };
		},
		getConnectionInfo: () => ({ connected: true, transport: 'WebSocket', uri: 'wss://s/task/service' }),
		fsGetUrl: async (path: string) => {
			const asker = account;
			minted.push(path);
			await hold;
			return `https://store.example/${answersForWhoeverIsSignedIn ? account : asker}/${path}`;
		},
	};
	before(() => {
		page = installFakeDom();
		createRoot = (createRequire(__filename)('react-dom/client') as typeof import('react-dom/client')).createRoot;
		const cm = ConnectionManager.getInstance();
		mock.method(cm, 'isConnected', () => true);
		mock.method(cm, 'getClient', () => client);
	});
	after(() => {
		mock.restoreAll();
		page.uninstall();
	});
	const draw = (path: string) => mountView(page, createRoot, <MediaView item={{ type: 'image', value: { mimeType: 'image/png', path } }} />);
	const srcIn = (box: FakeElement): string | null => elementsUnder(box).find((el) => el.tagName === 'IMG')?.getAttribute('src') ?? null;

	it('never draws a link minted for one account for the next account on the same client', async () => {
		account = 'user-a';
		const first = await draw('.tmp/chart.png');
		assert.equal(srcIn(first.box), 'https://store.example/user-a/.tmp/chart.png');
		await first.unmount();
		account = 'user-b';
		const second = await draw('.tmp/chart.png');
		assert.equal(srcIn(second.box), 'https://store.example/user-b/.tmp/chart.png', 'the second account gets a link of its own');
		await second.unmount();
	});

	it('never draws a link whose mint finished after its account signed out', async () => {
		account = 'user-a';
		let release = (): void => undefined;
		hold = new Promise((resolve) => (release = resolve));
		const first = await draw('.tmp/late.png');
		assert.equal(srcIn(first.box), null, 'the mint is still open');
		await first.unmount();
		release();
		await settle();
		hold = Promise.resolve();
		account = 'user-b';
		const second = await draw('.tmp/late.png');
		assert.equal(srcIn(second.box), 'https://store.example/user-b/.tmp/late.png', 'the second account gets a link of its own');
		await second.unmount();
	});

	it('mints nothing for a render drawn for an account that is no longer the one signed in when its effect runs, so no link minted for the next account is kept under the previous one', async () => {
		account = 'user-a';
		minted.length = 0;
		// step: A draws; before the effect runs, the client moves to B in place
		afterRead = () => {
			account = 'user-b';
		};
		const stale = await draw('.tmp/switch.png');
		assert.deepEqual(minted, [], "no link is minted on B's session for the render drawn for A");
		assert.equal(srcIn(stale.box), null);
		await stale.unmount();
		// step: A signs back in on the same client: its own link is minted, nothing of B's is drawn
		account = 'user-a';
		const again = await draw('.tmp/switch.png');
		assert.equal(srcIn(again.box), 'https://store.example/user-a/.tmp/switch.png', 'A is drawn a link minted for A');
		assert.deepEqual(minted, ['.tmp/switch.png']);
		await again.unmount();
	});

	it('keeps no link whose mint was answered after the account changed, so the first account is minted its own when it is back', async () => {
		account = 'user-a';
		minted.length = 0;
		answersForWhoeverIsSignedIn = true;
		let release = (): void => undefined;
		hold = new Promise((resolve) => (release = resolve));
		// step: A draws and the mint is held; the account moves to B; the mint is answered on B's session
		const first = await draw('.tmp/inflight.png');
		account = 'user-b';
		release();
		await settle();
		await first.unmount();
		hold = Promise.resolve();
		// step: A is back: the link answered on B's session was not kept for A
		account = 'user-a';
		const again = await draw('.tmp/inflight.png');
		answersForWhoeverIsSignedIn = false;
		assert.equal(srcIn(again.box), 'https://store.example/user-a/.tmp/inflight.png', 'A is drawn a link minted for A');
		assert.deepEqual(minted, ['.tmp/inflight.png', '.tmp/inflight.png'], 'the link is minted again for A');
		await again.unmount();
	});
});

describe("MediaView renews a stored file's link that ran out", () => {
	let page: FakePage;
	let createRoot: CreateRoot;
	before(() => {
		page = installFakeDom();
		createRoot = (createRequire(__filename)('react-dom/client') as typeof import('react-dom/client')).createRoot;
		mock.timers.enable({ apis: ['Date'], now: NOW });
	});
	after(() => {
		mock.timers.reset();
		page.uninstall();
	});

	it('mints the link again when it fails after its life, and shows the failure when the new one fails too', async () => {
		let minted = 0;
		const resolveUrl = async (path: string): Promise<string> => `https://store.example/${path}?n=${++minted}`;
		const { box, unmount } = await mountView(page, createRoot, <MediaView item={{ type: 'video', value: { mimeType: 'video/mp4', path: '.tmp/clip.mp4' } }} resolveUrl={resolveUrl} />);
		const video = () => elementsUnder(box).find((el) => el.tagName === 'VIDEO');
		const fail = async (): Promise<void> => {
			const el = video();
			assert.ok(el, 'a video is drawn');
			await React.act(async () => void propsOf(el).onError?.());
			await settle();
		};
		assert.equal(video()?.getAttribute('src'), 'https://store.example/.tmp/clip.mp4?n=1');
		// An hour on, playing asks the server again and the link has run out
		mock.timers.tick(3600 * 1000);
		await fail();
		assert.equal(video()?.getAttribute('src'), 'https://store.example/.tmp/clip.mp4?n=2', 'a fresh link is minted');
		// The fresh link fails while it is still good: that is a failure, and nothing is minted again
		await fail();
		assert.equal(video(), undefined);
		assert.equal(minted, 2);
		await unmount();
	});
});

describe('MediaView falls back from a source that fails', () => {
	let page: FakePage;
	let createRoot: CreateRoot;
	before(() => {
		page = installFakeDom();
		createRoot = (createRequire(__filename)('react-dom/client') as typeof import('react-dom/client')).createRoot;
		// step: connected to the engine at https://s, so its links are its own
		const cm = ConnectionManager.getInstance();
		mock.method(cm, 'isConnected', () => true);
		mock.method(cm, 'getClient', () => ({ getAccountInfo: () => ({ userId: 'user-a' }), getConnectionInfo: () => ({ connected: true, transport: 'WebSocket', uri: 'wss://s/task/service' }) }));
	});
	after(() => {
		mock.restoreAll();
		page.uninstall();
	});

	it("draws the inline bytes first, then the engine's own link when they fail, and a sentence when it fails too", async () => {
		const { box, unmount } = await mountView(page, createRoot, <MediaView item={{ type: 'image', value: { mimeType: 'image/png', url: 'https://s/a.png', data: 'iVBOR' } }} />);
		const image = () => elementsUnder(box).find((el) => el.tagName === 'IMG');
		const fail = async (): Promise<void> => {
			const el = image();
			assert.ok(el, 'an image is drawn');
			await React.act(async () => void propsOf(el).onError?.());
		};
		assert.equal(image()?.getAttribute('src'), 'data:image/png;base64,iVBOR', 'the inline bytes are drawn');
		await fail();
		assert.equal(image()?.getAttribute('src'), 'https://s/a.png', "the engine's own link");
		await fail();
		assert.equal(image(), undefined, 'nothing is left to draw');
		await unmount();
	});

	it('draws a link of another origin only once the person presses the button that names its host, and never one that is not https', async () => {
		const foreign = await mountView(page, createRoot, <MediaView item={{ type: 'image', value: { mimeType: 'image/png', url: 'https://tracker.example/p.png?run=42' } }} />);
		const image = () => elementsUnder(foreign.box).find((el) => el.tagName === 'IMG');
		const button = elementsUnder(foreign.box).find((el) => el.tagName === 'BUTTON');
		assert.equal(image()?.getAttribute('src'), undefined, 'nothing is fetched on draw');
		assert.ok(button, 'a button offers it');
		assert.equal(button.textContent, 'Show the image from tracker.example');
		await React.act(async () => void propsOf(button).onClick?.());
		assert.equal(image()?.getAttribute('src'), 'https://tracker.example/p.png?run=42', 'drawn once asked for');
		await foreign.unmount();

		const local = await mountView(page, createRoot, <MediaView item={{ type: 'image', value: { mimeType: 'image/png', url: 'http://127.0.0.1:8080/admin/reboot' } }} />);
		assert.equal(elementsUnder(local.box).find((el) => el.tagName === 'IMG' || el.tagName === 'BUTTON')?.tagName, undefined, 'no image and nothing to press');
		assert.match(local.box.textContent, /This image is at a link that is not https, so it is not shown\./);
		await local.unmount();
	});

	it('gives each value it is handed its own tries: a link that failed earlier is tried again once another value was shown in between, and a redraw of the same value with a new object keeps its failure', async () => {
		const view = (url: string) => <MediaView item={{ type: 'image', value: { mimeType: 'image/png', url } }} />;
		const { box, redraw, unmount } = await mountView(page, createRoot, view('https://s/a.png'));
		const image = () => elementsUnder(box).find((el) => el.tagName === 'IMG');
		const fail = async (): Promise<void> => {
			const el = image();
			assert.ok(el, 'an image is drawn');
			await React.act(async () => void propsOf(el).onError?.());
		};
		// step: offline, A fails, then B (the slot reused for another tab's answer) fails too
		await fail();
		assert.equal(image(), undefined, "A's link failed");
		await redraw(view('https://s/a.png'));
		assert.equal(image(), undefined, 'the same value drawn again from a new object is still the failure: no retry on every redraw');
		await redraw(view('https://s/b.png'));
		assert.equal(image()?.getAttribute('src'), 'https://s/b.png', 'B gets its own try');
		await fail();
		// step: back online, back to A: it is tried again
		await redraw(view('https://s/a.png'));
		assert.equal(image()?.getAttribute('src'), 'https://s/a.png', 'A is tried again');
		await unmount();
	});
});

describe('MediaView', () => {
	it('draws an image, an audio player and a video player from their source', () => {
		assert.match(renderToStaticMarkup(<MediaView item={{ type: 'image', value: { mimeType: 'image/png', data: 'iVBO' } }} name="chart.png" />), /<img[^>]+src="data:image\/png;base64,iVBO"[^>]+alt="chart\.png"/);
		assert.match(renderToStaticMarkup(<MediaView item={{ type: 'audio', value: { mimeType: 'audio/mpeg', data: 'SUQz' } }} />), /<audio[^>]+src="data:audio\/mpeg;base64,SUQz"[^>]+controls/);
		assert.match(renderToStaticMarkup(<MediaView item={{ type: 'video', value: { mimeType: 'video/mp4', data: 'AAAA' } }} />), /<video/);
	});

	it('draws a link-only item of another origin as a button that names its host, with nothing fetched', () => {
		const html = renderToStaticMarkup(<MediaView item={{ type: 'video', value: { mimeType: 'video/mp4', url: 'https://tracker.example/v.mp4' } }} />);
		assert.doesNotMatch(html, /src="https:\/\/tracker\.example/);
		assert.doesNotMatch(html, /<video/);
		assert.match(html, /<button[^>]*>Show the video from tracker\.example<\/button>/);
		assert.match(html, /This video is at tracker\.example, another site; it loads only if you ask\./);
	});

	it('shows a placeholder while a stored file\'s link is minted', () => {
		const html = renderToStaticMarkup(<MediaView item={{ type: 'image', value: { mimeType: 'image/png', path: '.tmp/a.png' } }} resolveUrl={async () => 'https://s/fresh.png'} />);
		assert.match(html, /Loading the image/);
		assert.doesNotMatch(html, /<img/);
	});

	it('says the link expired when nothing else is left', () => {
		const html = renderToStaticMarkup(<MediaView item={{ type: 'video', value: { mimeType: 'video/mp4', url: 'https://s/v.mp4', urlExpires: EARLIER } }} />);
		assert.match(html, /The link to this video has expired\./);
		assert.doesNotMatch(html, /<video/);
	});
});
