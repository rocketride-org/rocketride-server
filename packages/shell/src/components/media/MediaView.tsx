// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * MediaView — the platform's one control for an image, an audio clip or a
 * video carried by an answer's (or a question's) media item.
 *
 * The source is the item's link (`url`) while it lasts, else its inline bytes
 * (`data`), else a fresh link to its stored file (`path`), asked of the
 * connected client's `fsGetUrl` (or of the host's own `resolveUrl`). A
 * placeholder shows while that link is fetched, and in place of the media when
 * nothing is left to show: a link that expired with no stored file behind it,
 * a file that could not be reached, or no connection to ask for one.
 */

import React, { useEffect, useState, type CSSProperties } from 'react';
import type { MediaItem, MediaValue } from 'rocketride';
import { useClient } from '../../hooks/useClient';

// =============================================================================
// TYPES
// =============================================================================

/** Props for the {@link MediaView} control. */
export interface IMediaViewProps {
	/** The image, audio or video item. */
	item: MediaItem;
	/** What the item is called in its alt text and its placeholder sentences ("chart.png"); default "This image" and the like. */
	name?: string;
	/** A gallery tile: fills its cell at a fixed height, cropped. Default: shown whole, up to the bubble's width. */
	tile?: boolean;
	/**
	 * Mints a link to a stored file from its path. Default: the connected client's `fsGetUrl`.
	 * A host with no shell connection (a test, a stand-alone page) passes its own.
	 */
	resolveUrl?: (path: string) => Promise<string>;
}

/**
 * Where a media value's source comes from, as {@link mediaSourceOf} decides it:
 * a `src` to draw now (with the stored file to fall back to if it fails), a
 * stored file to mint a link for, or nothing left to show.
 */
export type MediaSourcePlan = { kind: 'src'; src: string; inline: boolean; fallbackPath?: string } | { kind: 'resolve'; path: string } | { kind: 'expired' };

// =============================================================================
// CONSTANTS
// =============================================================================

/** How long a minted link is asked to last, in seconds (the server's cap). */
const LINK_SECONDS = 3600;

/** A link this close to its expiry is treated as expired, in ms. */
const EXPIRY_MARGIN_MS = 5000;

/** The noun each media type is called by in its sentences. */
const NOUNS: Record<MediaItem['type'], string> = { image: 'image', audio: 'audio clip', video: 'video' };

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	full: {
		display: 'block',
		maxWidth: '100%',
		maxHeight: 360,
		borderRadius: 8,
		backgroundColor: 'var(--rr-bg-surface-alt)',
		margin: '4px 0',
	} as CSSProperties,
	fullWide: {
		display: 'block',
		width: '100%',
		maxHeight: 360,
		borderRadius: 8,
		backgroundColor: 'var(--rr-bg-surface-alt)',
		margin: '4px 0',
	} as CSSProperties,
	tile: {
		display: 'block',
		width: '100%',
		maxHeight: 220,
		borderRadius: 8,
		objectFit: 'cover',
		backgroundColor: 'var(--rr-bg-surface-alt)',
	} as CSSProperties,
	placeholder: {
		minHeight: 64,
		borderRadius: 8,
		border: '1px dashed var(--rr-border)',
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		textAlign: 'center',
		padding: 8,
		margin: '4px 0',
		fontSize: 11.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	placeholderTile: {
		height: 110,
		borderRadius: 8,
		border: '1px dashed var(--rr-border)',
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		textAlign: 'center',
		padding: 8,
		fontSize: 11.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

// =============================================================================
// SOURCE
// =============================================================================

/**
 * Whether a link's expiry has passed (or is about to). An expiry that does not
 * parse is not trusted to have passed: the element's own load error decides.
 *
 * @param urlExpires - The link's expiry (ISO 8601), if it has one.
 * @param now - The time to compare with (epoch ms).
 * @returns True when the link should not be used.
 */
function linkExpired(urlExpires: string | undefined, now: number): boolean {
	if (!urlExpires) return false;
	const at = Date.parse(urlExpires);
	return !Number.isNaN(at) && at - EXPIRY_MARGIN_MS <= now;
}

/**
 * Where a media value's source comes from: its link while it lasts, else its
 * inline bytes as a `data:` URL, else its stored file (a link is minted for
 * it), else nothing. A drawn source keeps the stored file as its fallback.
 *
 * @param value - The media value.
 * @param now - The time links are checked against (epoch ms); default now.
 * @returns The plan.
 */
export function mediaSourceOf(value: MediaValue, now: number = Date.now()): MediaSourcePlan {
	const fallback = value.path ? { fallbackPath: value.path } : {};
	if (value.url && !linkExpired(value.urlExpires, now)) return { kind: 'src', src: value.url, inline: false, ...fallback };
	if (value.data) return { kind: 'src', src: `data:${value.mimeType};base64,${value.data}`, inline: true, ...fallback };
	if (value.path) return { kind: 'resolve', path: value.path };
	return { kind: 'expired' };
}

// =============================================================================
// LINK CACHE
// =============================================================================

/** Links minted for stored files, per minting owner (a client or a host's resolver), so a redraw asks again only once a link runs out. */
const linkCache = new WeakMap<object, Map<string, { url: string; until: number }>>();

/**
 * A cached link to a stored file, if one is still good.
 *
 * @param owner - The client or resolver that minted it.
 * @param path - The stored file's path.
 * @returns The link, or undefined.
 */
function cachedLink(owner: object, path: string): string | undefined {
	const hit = linkCache.get(owner)?.get(path);
	return hit && hit.until > Date.now() ? hit.url : undefined;
}

/**
 * Remembers a minted link until shortly before it runs out.
 *
 * @param owner - The client or resolver that minted it.
 * @param path - The stored file's path.
 * @param url - The link.
 */
function rememberLink(owner: object, path: string, url: string): void {
	let links = linkCache.get(owner);
	if (!links) linkCache.set(owner, (links = new Map()));
	links.set(path, { url, until: Date.now() + LINK_SECONDS * 1000 - 60_000 });
}

/**
 * Forgets a link that failed to load, so the next draw mints a new one.
 *
 * @param owner - The client or resolver that minted it.
 * @param path - The stored file's path.
 */
function forgetLink(owner: object, path: string): void {
	linkCache.get(owner)?.delete(path);
}

// =============================================================================
// PIECES
// =============================================================================

/**
 * A placeholder in the media's place: a dashed box with one sentence.
 *
 * @param props - The sentence and the layout.
 * @returns The placeholder.
 */
const Placeholder: React.FC<{ text: string; tile?: boolean }> = ({ text, tile }) => <div style={tile ? styles.placeholderTile : styles.placeholder}>{text}</div>;

/**
 * The media element for a drawable source.
 *
 * @param props - The media type, its source, its label, the layout and the load-error handler.
 * @returns The element.
 */
const MediaElement: React.FC<{ type: MediaItem['type']; src: string; label: string; tile?: boolean; onError: () => void }> = ({ type, src, label, tile, onError }) => {
	if (type === 'image') {
		// Raw <img>: this control is the shell's image control; nothing below it draws images.
		return <img src={src} alt={label} style={tile ? styles.tile : styles.full} onError={onError} />;
	}
	if (type === 'audio') {
		// Raw <audio>: this control is the shell's audio control; nothing below it plays audio.
		return <audio src={src} controls aria-label={label} style={tile ? styles.tile : styles.fullWide} onError={onError} />;
	}
	// Raw <video>: this control is the shell's video control; nothing below it plays video.
	return <video src={src} controls aria-label={label} style={tile ? styles.tile : styles.full} onError={onError} />;
};

/**
 * A stored file's media: mints a link to it (once per link lifetime), shows a
 * placeholder while it does, and a sentence when it cannot.
 *
 * @param props - The item's type, its stored path, its label, the layout and an optional resolver.
 * @returns The media or its placeholder.
 */
const StoredMedia: React.FC<{ type: MediaItem['type']; path: string; label: string; noun: string; tile?: boolean; resolveUrl?: (path: string) => Promise<string> }> = ({ type, path, label, noun, tile, resolveUrl }) => {
	const client = useClient();
	const owner: object | null = resolveUrl ?? client;
	const [state, setState] = useState<{ path: string; owner: object | null; src: string | null; failed: boolean }>(() => ({ path, owner, src: owner ? (cachedLink(owner, path) ?? null) : null, failed: false }));
	// step: a new path or a new minting owner starts over (this slot may be reused for another item)
	const current = state.path === path && state.owner === owner ? state : { path, owner, src: owner ? (cachedLink(owner, path) ?? null) : null, failed: false };

	useEffect(() => {
		if (current.src || current.failed) return undefined;
		// The host's resolver, else the connected client's link; with neither there is nothing to ask
		const mint = resolveUrl ?? (client ? (p: string) => client.fsGetUrl(p, LINK_SECONDS) : undefined);
		if (!owner || !mint) return undefined;
		let live = true;
		mint(path)
			.then((url) => {
				rememberLink(owner, path, url);
				if (live) setState({ path, owner, src: url, failed: false });
			})
			.catch(() => {
				if (live) setState({ path, owner, src: null, failed: true });
			});
		return () => {
			live = false;
		};
	}, [path, owner, resolveUrl, client, current.src, current.failed]);

	if (!owner) return <Placeholder tile={tile} text={`${label} is kept in your files; it shows once you are connected.`} />;
	if (current.failed) return <Placeholder tile={tile} text={`${label} could not be loaded.`} />;
	if (!current.src) return <Placeholder tile={tile} text={`Loading the ${noun}…`} />;
	return (
		<MediaElement
			type={type}
			src={current.src}
			label={label}
			tile={tile}
			onError={() => {
				forgetLink(owner, path);
				setState({ path, owner, src: null, failed: true });
			}}
		/>
	);
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Draws one media item: the image, the audio player or the video player, or a
 * placeholder while its link is fetched or when it can no longer be shown.
 *
 * @param props - {@link IMediaViewProps}.
 * @returns The media element or its placeholder.
 */
export function MediaView({ item, name, tile, resolveUrl }: IMediaViewProps): React.ReactElement {
	const noun = NOUNS[item.type];
	const label = name ?? `This ${noun}`;
	const plan = mediaSourceOf(item.value);
	// The source that failed, not a flag: when this slot is reused for another item, the new source gets its own try.
	const [failedSrc, setFailedSrc] = useState<string | null>(null);

	if (plan.kind === 'resolve') return <StoredMedia type={item.type} path={plan.path} label={label} noun={noun} tile={tile} resolveUrl={resolveUrl} />;
	if (plan.kind === 'expired') return <Placeholder tile={tile} text={`The link to ${name ?? `this ${noun}`} has expired.`} />;
	if (failedSrc === plan.src) {
		// step: a link that no longer loads falls back to the stored file behind it, when there is one
		if (plan.fallbackPath) return <StoredMedia type={item.type} path={plan.fallbackPath} label={label} noun={noun} tile={tile} resolveUrl={resolveUrl} />;
		return <Placeholder tile={tile} text={plan.inline ? `${label} could not be shown.` : `The link to ${name ?? `this ${noun}`} has expired.`} />;
	}
	return <MediaElement type={item.type} src={plan.src} label={label} tile={tile} onError={() => setFailedSrc(plan.src)} />;
}
