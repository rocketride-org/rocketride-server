// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The person's media settings as the page keeps them (MediaFeed): a write goes to the workspace settings as the
// stored text, and the feed holds it at once, before the workspace's next push brings it back to every view that
// listens; an unchanged push tells no one; clearing a kind (Disabled) resets its setting to the default, so
// nothing is stored for it; and a value that is not a setting, an old "disabled" text included, reads as none.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { AGENT_MEDIA_KEYS } from 'shared/tools/toolSettings';
import { MediaFeed } from './mediaFeed';

/** A workspace's settings in memory: a write is stored (undefined resets it), then pushed to the feed, as RocketApp pushes each change. */
function workspaceOver(): { feed: MediaFeed; stored: Map<string, string> } {
	const stored = new Map<string, string>();
	const feed: MediaFeed = new MediaFeed((key, value) => {
		if (value === undefined) stored.delete(key);
		else stored.set(key, value);
		feed.push(Object.fromEntries(stored));
	});
	return { feed, stored };
}

test('a media setting written in one view is stored as its text and every view that listens follows; an unchanged push tells no one; Disabled clears it', () => {
	const { feed, stored } = workspaceOver();
	const heard: string[] = [];
	feed.subscribe(() => void heard.push('chat'));
	feed.subscribe(() => void heard.push('start screen'));
	feed.write('image', { service: 'rocketride.image_generate_local', model: 'sdxl-base' });
	assert.deepEqual([...stored], [[AGENT_MEDIA_KEYS.image, 'rocketride.image_generate_local/sdxl-base']]);
	assert.deepEqual(feed.read(), { image: { service: 'rocketride.image_generate_local', model: 'sdxl-base' } });
	assert.deepEqual(heard, ['chat', 'start screen'], 'each view hears it once: the push that brought it back held the same');
	const before = feed.read();
	feed.push(Object.fromEntries(stored));
	assert.equal(heard.length, 2, 'an unchanged push tells no one');
	assert.equal(feed.read(), before, 'and keeps the same object, so a view reading it draws nothing new');
	feed.write('image', undefined);
	assert.deepEqual([...stored], [], 'Disabled resets the setting: the default, never stored');
	assert.deepEqual(feed.read(), {});
});

test("a write is held at once, before the workspace's push brings it back: the turn a chosen model carries on reads it", () => {
	const writes: Array<[string, string | undefined]> = [];
	const feed = new MediaFeed((key, value) => void writes.push([key, value]));
	feed.write('audio', { service: 'rocketride.audio_generate_gemini', model: 'speech-1' });
	assert.deepEqual(feed.read(), { audio: { service: 'rocketride.audio_generate_gemini', model: 'speech-1' } }, 'no push yet');
	assert.deepEqual(writes, [[AGENT_MEDIA_KEYS.audio, 'rocketride.audio_generate_gemini/speech-1']]);
	// step: a workspace that did not keep it (its push holds nothing) takes it back
	feed.push({});
	assert.deepEqual(feed.read(), {});
});

test('a value that is not a media setting reads as none, an old "disabled" text included: the kind is off, which is never stored', () => {
	const feed = new MediaFeed(() => undefined);
	feed.push({ [AGENT_MEDIA_KEYS.image]: '', [AGENT_MEDIA_KEYS.audio]: 'disabled', [AGENT_MEDIA_KEYS.video]: 42 });
	assert.deepEqual(feed.read(), {});
});
