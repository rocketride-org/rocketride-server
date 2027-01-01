// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// Unit tests: one media-lane result entry, by value or by reference, as a MediaValue.
//
// Run via `shared:test` (node --import tsx --test), matching the package convention.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { isLaneReference, laneMediaName, laneMediaValue } from './laneMedia';

test('by value: base64 in the lane key is inline data', () => {
	assert.deepEqual(laneMediaValue('image', { mimeType: 'image/png', image: 'iVBOR', metadata: { name: 'a.png' } }), { mimeType: 'image/png', data: 'iVBOR' });
	// a JPEG's base64 begins '/9j/', an MP3 frame's '//': data, not a server path
	assert.deepEqual(laneMediaValue('image', { mimeType: 'image/jpeg', image: '/9j/4AAQSkZJRg==' }), { mimeType: 'image/jpeg', data: '/9j/4AAQSkZJRg==' });
	assert.deepEqual(laneMediaValue('audio', { mimeType: 'audio/mpeg', audio: '//uQxAAAAAAA' }), { mimeType: 'audio/mpeg', data: '//uQxAAAAAAA' });
});

test('by value: a link in the lane key or a url field is a link', () => {
	assert.deepEqual(laneMediaValue('video', { mimeType: 'video/mp4', video: 'https://store.example/v.mp4?sig=1' }), { mimeType: 'video/mp4', url: 'https://store.example/v.mp4?sig=1' });
	assert.deepEqual(laneMediaValue('image', { mimeType: 'image/png', image: '/task/fetch?token=x' }), { mimeType: 'image/png', url: '/task/fetch?token=x' });
	assert.deepEqual(laneMediaValue('audio', { mimeType: 'audio/mpeg', url: '/task/fetch?token=x' }), { mimeType: 'audio/mpeg', url: '/task/fetch?token=x' });
});

test('by reference: the path, the link and its expiry; the path alone when the store gave no link', () => {
	const entry = { mimeType: 'image/png', path: '.tmp/2026-12/abc.png', url: 'https://store.example/abc.png?sig=1', urlExpires: '2026-12-24T18:00:00Z', metadata: { name: 'chart.png' } };
	assert.equal(isLaneReference(entry), true);
	assert.deepEqual(laneMediaValue('image', entry), { mimeType: 'image/png', path: '.tmp/2026-12/abc.png', url: 'https://store.example/abc.png?sig=1', urlExpires: '2026-12-24T18:00:00Z' });
	assert.deepEqual(laneMediaValue('video', { mimeType: 'video/mp4', path: '.tmp/2026-12/v.mp4' }), { mimeType: 'video/mp4', path: '.tmp/2026-12/v.mp4' });
	assert.equal(laneMediaName(entry), 'chart.png');
});

test('both shapes name the type mimeType: a by-value entry keeps its own type beside its payload', () => {
	const byValue = { mimeType: 'video/webm', video: 'GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQ' };
	assert.equal(isLaneReference(byValue), false);
	assert.deepEqual(laneMediaValue('video', byValue), { mimeType: 'video/webm', data: byValue.video });
});

test('an entry written before the type was named mimeType keeps its bytes, with the lane placeholder type', () => {
	// the by-value form released before this change: {mime_type, <lane>}; nothing reads that key now
	assert.deepEqual(laneMediaValue('image', { mime_type: 'image/png', image: 'iVBOR' }), { mimeType: 'image/*', data: 'iVBOR' });
});

test('entries with no payload are not media values', () => {
	assert.equal(laneMediaValue('image', { mimeType: 'image/png' }), null);
	assert.equal(isLaneReference({ mimeType: 'image/png', path: '' }), false);
	assert.equal(laneMediaValue('image', 'x'), null);
	assert.equal(laneMediaValue('image', null), null);
});
