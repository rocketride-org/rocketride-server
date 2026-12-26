// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * laneMedia — one media-lane result entry (what the Return Image, Audio and
 * Video nodes write under an `image`, `audio` or `video` result field) as the
 * SDK's MediaValue, so every reader draws it the way it draws an answer's
 * media item (through the shell's MediaView).
 *
 * Two shapes are read, both naming their type `mimeType`:
 *   - by value (the default): `{mimeType, <lane>: <base64>, metadata?}`; a
 *     link in the lane's key, or in a `url` / `link` field, is read as a link;
 *   - by reference: `{mimeType, path, url?, urlExpires?, metadata?}`, a file in
 *     the caller's storage (`.tmp/...`) with, when the store gave one, a link.
 * A by-value entry with no `mimeType` (one written before the type was named
 * `mimeType` in both shapes, which called it `mime_type`) is read with the
 * lane's placeholder type (`image/*`).
 */

import type { MediaValue } from 'rocketride';
import { isRecord } from './jsonRecord';

/** The media lanes. */
export type MediaLaneType = 'image' | 'audio' | 'video';

/** A character base64 never holds: a value with one is not inline data. */
const NOT_BASE64 = /[^A-Za-z0-9+/=]/;

/**
 * Whether a lane entry is the by-reference shape: a camelCase `mimeType` and
 * a `path` in the caller's storage.
 *
 * @param entry - The entry as returned.
 * @returns True for a by-reference entry.
 */
export function isLaneReference(entry: unknown): entry is Record<string, unknown> & { mimeType: string; path: string } {
	return isRecord(entry) && typeof entry.mimeType === 'string' && entry.mimeType.length > 0 && typeof entry.path === 'string' && entry.path.length > 0;
}

/**
 * A media-lane result entry as a MediaValue, from either shape (see the
 * module note), or null when it carries nothing to show. By value: an
 * explicit link field wins, then the lane's own value; in the lane's key a
 * leading slash alone is not a link (base64 starts with one too: a JPEG's
 * begins `/9j/`, an MP3 frame's `//`), so a server path there must hold a
 * character base64 never does (`/task/fetch?token=…`).
 *
 * @param lane - The media lane.
 * @param entry - The entry as returned.
 * @returns The media value, or null.
 */
export function laneMediaValue(lane: MediaLaneType, entry: unknown): MediaValue | null {
	if (!isRecord(entry)) return null;

	// ── By reference ──────────────────────────────────────────────────────
	if (isLaneReference(entry)) {
		const value: MediaValue = { mimeType: entry.mimeType, path: entry.path };
		if (typeof entry.url === 'string' && entry.url) value.url = entry.url;
		if (typeof entry.urlExpires === 'string' && entry.urlExpires) value.urlExpires = entry.urlExpires;
		return value;
	}

	// ── By value ──────────────────────────────────────────────────────────
	const mimeType = typeof entry.mimeType === 'string' && entry.mimeType ? entry.mimeType : `${lane}/*`;
	const linkField = [entry.url, entry.link].find((v): v is string => typeof v === 'string' && v.length > 0);
	const own = entry[lane];
	const payload = linkField ?? (typeof own === 'string' && own ? own : null);
	if (!payload) return null;
	const isLink = linkField ? /^(https?:)?\/\//i.test(payload) || payload.startsWith('/') : /^https?:\/\//i.test(payload) || (payload.startsWith('/') && NOT_BASE64.test(payload));
	return isLink ? { mimeType, url: payload } : { mimeType, data: payload };
}

/**
 * The number of bytes base64 text holds (an inline media value's `data`), so
 * a reader can say how large inline media is without decoding it.
 *
 * @param data - The base64 text.
 * @returns The byte count.
 */
export function base64Bytes(data: string): number {
	const padding = data.endsWith('==') ? 2 : data.endsWith('=') ? 1 : 0;
	return Math.max(0, Math.floor((data.length * 3) / 4) - padding);
}

/**
 * The entry's own name, when its metadata carries one.
 *
 * @param entry - The entry as returned.
 * @returns The name, or undefined.
 */
export function laneMediaName(entry: unknown): string | undefined {
	const metadata = isRecord(entry) && isRecord(entry.metadata) ? entry.metadata : null;
	return metadata && typeof metadata.name === 'string' && metadata.name ? metadata.name : undefined;
}
