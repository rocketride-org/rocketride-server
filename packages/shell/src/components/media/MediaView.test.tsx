// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** node:test suite for MediaView: where a media item's source comes from, and what it draws for each. */

/// <reference types="node" />

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import { MediaView, mediaSourceOf } from './MediaView';

const NOW = Date.parse('2026-12-24T12:00:00Z');
const LATER = '2026-12-24T18:00:00Z';
const EARLIER = '2026-12-24T06:00:00Z';

describe('mediaSourceOf', () => {
	it('draws a live link first, keeping the stored file as its fallback', () => {
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png', urlExpires: LATER, path: '.tmp/a.png' }, NOW), { kind: 'src', src: 'https://s/a.png', inline: false, fallbackPath: '.tmp/a.png' });
		assert.deepEqual(mediaSourceOf({ mimeType: 'image/png', url: 'https://s/a.png' }, NOW), { kind: 'src', src: 'https://s/a.png', inline: false });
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
