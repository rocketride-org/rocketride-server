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

describe('mediaSourceOf', () => {
	it('draws a live link first', () => {
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png', urlExpires: LATER, path: '.tmp/a.png', data: 'iVBO' }, NOW), { kind: 'src', src: 'https://s/a.png', inline: false });
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png' }, NOW), { kind: 'src', src: 'https://s/a.png', inline: false });
	});

	it('after a source fails to load, tries the next one: the inline bytes, then the stored file; with none left it says why', () => {
		const value = { mimeType: 'image/png', url: 'https://s/a.png', data: 'iVBO', path: '.tmp/a.png' };
		const inline = 'data:image/png;base64,iVBO';
		assert.deepEqual(mediaSourceOf(value, NOW, ['https://s/a.png']), { kind: 'src', src: inline, inline: true }, 'the link failed: the inline bytes');
		assert.deepEqual(mediaSourceOf(value, NOW, ['https://s/a.png', inline]), { kind: 'resolve', path: '.tmp/a.png' }, 'both failed: the stored file');
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png', data: 'iVBO' }, NOW, ['https://s/a.png', inline]), { kind: 'failed' }, 'the bytes did not draw');
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png' }, NOW, ['https://s/a.png']), { kind: 'expired' }, 'only a link, and it no longer loads');
	});

	it('draws inline bytes as a data URL when there is no live link', () => {
		assert.deepEqual(mediaSourceOf({ mimeType: 'audio/mpeg', data: 'SUQz' }, NOW), { kind: 'src', src: 'data:audio/mpeg;base64,SUQz', inline: true });
	});

	it('mints a link for the stored file when the link expired or there is none', () => {
		assert.deepEqual(mediaSourceOf({ mimeType: 'video/mp4', url: 'https://s/v.mp4', urlExpires: EARLIER, path: '.tmp/v.mp4' }, NOW), { kind: 'resolve', path: '.tmp/v.mp4' });
		assert.deepEqual(mediaSourceOf({ mimeType: 'video/mp4', path: '.tmp/v.mp4' }, NOW), { kind: 'resolve', path: '.tmp/v.mp4' });
	});

	it('has nothing left when an expired link is all there is', () => {
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png', urlExpires: EARLIER }, NOW), { kind: 'expired' });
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
	const client = {
		getAccountInfo: () => ({ userId: account }),
		fsGetUrl: async (path: string) => {
			const minter = account;
			await hold;
			return `https://store.example/${minter}/${path}`;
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

describe('MediaView falls back from a link that fails', () => {
	let page: FakePage;
	let createRoot: CreateRoot;
	before(() => {
		page = installFakeDom();
		createRoot = (createRequire(__filename)('react-dom/client') as typeof import('react-dom/client')).createRoot;
	});
	after(() => page.uninstall());

	it('draws the inline bytes when the link fails, and a sentence when they fail too', async () => {
		const { box, unmount } = await mountView(page, createRoot, <MediaView item={{ type: 'image', value: { mimeType: 'image/png', url: 'https://s/a.png', data: 'iVBOR' } }} />);
		const image = () => elementsUnder(box).find((el) => el.tagName === 'IMG');
		const fail = async (): Promise<void> => {
			const el = image();
			assert.ok(el, 'an image is drawn');
			await React.act(async () => void propsOf(el).onError?.());
		};
		assert.equal(image()?.getAttribute('src'), 'https://s/a.png');
		await fail();
		assert.equal(image()?.getAttribute('src'), 'data:image/png;base64,iVBOR', 'the inline bytes are drawn');
		await fail();
		assert.equal(image(), undefined, 'nothing is left to draw');
		await unmount();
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
		assert.match(renderToStaticMarkup(<MediaView item={{ type: 'image', value: { mimeType: 'image/png', url: 'https://s/a.png' } }} name="chart.png" />), /<img[^>]+src="https:\/\/s\/a\.png"[^>]+alt="chart\.png"/);
		assert.match(renderToStaticMarkup(<MediaView item={{ type: 'audio', value: { mimeType: 'audio/mpeg', data: 'SUQz' } }} />), /<audio[^>]+src="data:audio\/mpeg;base64,SUQz"[^>]+controls/);
		assert.match(renderToStaticMarkup(<MediaView item={{ type: 'video', value: { mimeType: 'video/mp4', url: 'https://s/v.mp4' } }} />), /<video/);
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
