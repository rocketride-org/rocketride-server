// =============================================================================
// Unit tests: media lane guards, wrap∘check composition, and the JsonTree cap.
//
// These pin the bug fixed on this branch: the media lanes' final-result entries
// {mimeType, <lane>, metadata?} (by value) and {mimeType, path, ...} (by reference) must be
// recognised by their guards AND survive the render_final wrap, or they drop to the JsonTree
// fallback — which must, in turn, never emit an unbounded string.
//
// Run via `shared:test` (node --import tsx --test), matching the package convention.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { LANE_RENDERERS } from './render_final';
import { isAudio } from './render_audio';
import { isVideo } from './render_video';
import { isImage } from './render_image';
import { JsonTree } from 'shared/components/json-tree';

type Lane = 'image' | 'audio' | 'video';
const LANES: Lane[] = ['image', 'audio', 'video'];
const guards: Record<Lane, (d: unknown) => boolean> = { image: isImage, audio: isAudio, video: isVideo };
const laneRenderer = (lane: Lane) => LANE_RENDERERS.find((r) => r.type === lane)!;

// The root cause: a wrap the guard can't recognise silently drops to JsonTree.
for (const lane of LANES) {
	test(`${lane}: render_final wrap ∘ check accepts the result entry`, () => {
		const r = laneRenderer(lane);
		assert.equal(r.check(r.wrap(lane, { mimeType: `${lane}/x`, [lane]: 'QUJD' })), true);
	});
}

// Guard shape matrix. Stream/metadata rows are regression guards: the live AVI
// trace dispatch (renderers/index.tsx) relies on these same guards.
for (const lane of LANES) {
	test(`${lane} guard: accepts base64, metadata and stream shapes; rejects the rest`, () => {
		const g = guards[lane];
		assert.equal(g({ mimeType: `${lane}/x`, [lane]: 'QUJD' }), true, 'base64');
		assert.equal(g({ mimeType: `${lane}/x`, [lane]: 'QUJD', metadata: { name: 'n' } }), true, 'base64+metadata');
		assert.equal(g({ action: 0, mimeType: `${lane}/x` }), true, 'live AVI stream BEGIN');
		assert.equal(g({ mimeType: `${lane}/x` }), false, 'mime alone');
		// the by-value form released before this change names the type mime_type: not drawn as media (JsonTree)
		assert.equal(g({ mime_type: `${lane}/x`, [lane]: 'QUJD' }), false, 'the old mime_type key');
		for (const junk of [null, undefined, 'x', 42, []]) assert.equal(g(junk), false, `junk ${String(junk)}`);
	});
}

test('image guard still accepts its {format, width} metadata shape', () => {
	assert.equal(isImage({ format: 'png', width: 10 }), true);
});
test('audio guard still accepts its {format, duration_seconds} metadata shape', () => {
	assert.equal(isAudio({ format: 'mp3', duration_seconds: 90 }), true);
});
test('audio guard rejects the legacy {url, aviAction, size} tracking dict', () => {
	assert.equal(isAudio({ url: 'u', aviAction: '0', mimeType: 'audio/mpeg', size: 0 }), false);
});

// Renderers emit real players.
test('video base64 renders <video>', () => {
	assert.match(renderToStaticMarkup(laneRenderer('video').render({ mimeType: 'video/mp4', video: 'QUJD' })), /<video/);
});
test('audio base64 renders <audio>', () => {
	assert.match(renderToStaticMarkup(laneRenderer('audio').render({ mimeType: 'audio/mpeg', audio: 'QUJD' })), /<audio/);
});
test('image base64 renders <img>', () => {
	assert.match(renderToStaticMarkup(laneRenderer('image').render({ mimeType: 'image/png', image: 'QUJD' })), /<img/);
});
test('a by-value entry draws and shows its own mimeType', () => {
	const html = renderToStaticMarkup(laneRenderer('image').render({ mimeType: 'image/webp', image: 'QUJD' }));
	assert.match(html, /<img[^>]+src="data:image\/webp;base64,QUJD"/);
	assert.match(html, />image\/webp</);
});

// By reference (the Return nodes' second form): {mimeType, path, url?, urlExpires?, metadata?}.
for (const lane of LANES) {
	test(`${lane}: a by-reference entry passes its guard and the render_final wrap`, () => {
		const entry = { mimeType: `${lane}/x`, path: `.tmp/2026-12/a.${lane}`, url: 'https://store.example/a?sig=1', urlExpires: '2999-01-01T00:00:00Z', metadata: { name: 'a' } };
		assert.equal(guards[lane](entry), true);
		const r = laneRenderer(lane);
		assert.equal(r.check(r.wrap(lane, entry)), true);
	});
}
test('a by-reference entry with a link draws from its stored file, never from the link it carries, and shows its path', () => {
	const html = renderToStaticMarkup(laneRenderer('image').render({ mimeType: 'image/png', path: '.tmp/2026-12/chart.png', url: 'https://store.example/chart.png?sig=1', urlExpires: '2999-01-01T00:00:00Z' }));
	assert.doesNotMatch(html, /src="https:\/\/store\.example/, "the entry's own link is not fetched");
	assert.match(html, /This image is kept in your files; it shows once you are connected\./, 'with no connection here, the stored file waits for one');
	assert.match(html, /\.tmp\/2026-12\/chart\.png/);
	assert.match(html, /image\/png/);
});
test('the audio guard still rejects {mimeType, url} with no path (the legacy tracking dict)', () => {
	assert.equal(isAudio({ mimeType: 'audio/mpeg', url: 'u' }), false);
});

// The safety net: JsonTree must never write a megabyte string into one node.
test('JsonTree caps a 5MB leaf string far below its own length', () => {
	const html = renderToStaticMarkup(createElement(JsonTree, { data: { mimeType: 'video/mp4', video: 'A'.repeat(5_000_000) } }));
	assert.ok(html.length < 5000, `expected capped output, got ${html.length}`);
});
