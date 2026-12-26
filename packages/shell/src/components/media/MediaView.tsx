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
 * a `src` to draw now, a stored file to mint a link for, or nothing left to
 * show: `expired` when what is left is a link that ran out or no longer loads,
 * `failed` when the inline bytes did not draw.
 */
export type MediaSourcePlan = { kind: 'src'; src: string; inline: boolean } | { kind: 'resolve'; path: string } | { kind: 'expired' } | { kind: 'failed' };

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
 * it), else nothing. A source that failed to load is passed over for the next
 * one in that order.
 *
 * @param value - The media value.
 * @param now - The time links are checked against (epoch ms); default now.
 * @param failed - The sources that failed to load.
 * @returns The plan.
 */
export function mediaSourceOf(value: MediaValue, now: number = Date.now(), failed: readonly string[] = []): MediaSourcePlan {
	const link = value.url && !linkExpired(value.urlExpires, now) ? value.url : undefined;
	if (link && !failed.includes(link)) return { kind: 'src', src: link, inline: false };
	const inline = value.data ? `data:${value.mimeType};base64,${value.data}` : undefined;
	if (inline && !failed.includes(inline)) return { kind: 'src', src: inline, inline: true };
	if (value.path) return { kind: 'resolve', path: value.path };
	// step: with nothing left, what failed last says why: the bytes, or the link
	return inline ? { kind: 'failed' } : { kind: 'expired' };
}

/**
 * Whether two media values draw from the same sources (link, bytes, stored file). Compared by content, not by
 * object: a redraw may hand the same value as a new object (an answer read out again), which is not a new value.
 *
 * @param a - One value.
 * @param b - The other.
 * @returns True when every source is the same.
 */
function sameSources(a: MediaValue, b: MediaValue): boolean {
	return a === b || (a.url === b.url && a.data === b.data && a.path === b.path && a.mimeType === b.mimeType);
}

// =============================================================================
// LINK CACHE
// =============================================================================

/**
 * Links minted for stored files, per minting owner (a client or a host's resolver), then per account and path,
 * so a redraw asks again only once a link runs out. A link opens its file for whoever holds it, and the client
 * outlives a sign-out and the next sign-in (in a VS Code webview it moves to another account in place), so a
 * link is kept under the account it was minted for and never drawn for another.
 */
const linkCache = new WeakMap<object, Map<string, { url: string; until: number }>>();

/**
 * The cache key of one account's link to one stored file.
 *
 * @param account - The signed-in account's user id ('' when there is none).
 * @param path - The stored file's path.
 * @returns The key.
 */
function linkKey(account: string, path: string): string {
	return `${account}\u0000${path}`;
}

/**
 * A cached link to a stored file, if one is still good.
 *
 * @param owner - The client or resolver that minted it.
 * @param account - The account it was minted for.
 * @param path - The stored file's path.
 * @returns The link and when it is taken to run out, or undefined.
 */
function cachedLink(owner: object, account: string, path: string): { url: string; until: number } | undefined {
	const hit = linkCache.get(owner)?.get(linkKey(account, path));
	return hit && hit.until > Date.now() ? hit : undefined;
}

/**
 * Remembers a minted link until shortly before it runs out, under the account it was minted for.
 *
 * @param owner - The client or resolver that minted it.
 * @param account - The account it was minted for.
 * @param path - The stored file's path.
 * @param url - The link.
 * @returns The link and when it is taken to run out (epoch ms).
 */
function rememberLink(owner: object, account: string, path: string, url: string): { url: string; until: number } {
	let links = linkCache.get(owner);
	if (!links) linkCache.set(owner, (links = new Map()));
	const link = { url, until: Date.now() + LINK_SECONDS * 1000 - 60_000 };
	links.set(linkKey(account, path), link);
	return link;
}

/**
 * What a minted link that failed to load leads to: a new link when it had run
 * out (a clip played or paused past the link's hour), so each link is renewed
 * at most once in its lifetime; else the failure, as a fresh link that does not
 * load will not load again.
 *
 * @param until - When the link was taken to run out (epoch ms).
 * @param now - The time of the failure (epoch ms).
 * @returns `renew` or `failed`.
 */
export function afterLinkError(until: number, now: number): 'renew' | 'failed' {
	return now >= until ? 'renew' : 'failed';
}

/**
 * Forgets a link that failed to load, so the next draw mints a new one.
 *
 * @param owner - The client or resolver that minted it.
 * @param account - The account it was minted for.
 * @param path - The stored file's path.
 */
function forgetLink(owner: object, account: string, path: string): void {
	linkCache.get(owner)?.delete(linkKey(account, path));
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
	// The account a link is minted for, and the only one it is drawn for
	const account = client?.getAccountInfo()?.userId ?? '';
	const fresh = (): { path: string; owner: object | null; account: string; link: { url: string; until: number } | null; failed: boolean } => ({ path, owner, account, link: owner ? (cachedLink(owner, account, path) ?? null) : null, failed: false });
	const [state, setState] = useState(fresh);
	// step: a new path, a new minting owner or another account starts over (this slot may be reused for another item)
	const current = state.path === path && state.owner === owner && state.account === account ? state : fresh();

	useEffect(() => {
		if (current.link || current.failed) return undefined;
		// The host's resolver, else the connected client's link; with neither there is nothing to ask
		const mint = resolveUrl ?? (client ? (p: string) => client.fsGetUrl(p, LINK_SECONDS) : undefined);
		if (!owner || !mint) return undefined;
		let live = true;
		mint(path)
			.then((url) => {
				// step: kept under the account it was asked for, even when that account signed out meanwhile, so no other account draws it
				const link = rememberLink(owner, account, path, url);
				if (live) setState({ path, owner, account, link, failed: false });
			})
			.catch(() => {
				if (live) setState({ path, owner, account, link: null, failed: true });
			});
		return () => {
			live = false;
		};
	}, [path, owner, account, resolveUrl, client, current.link, current.failed]);

	if (!owner) return <Placeholder tile={tile} text={`${label} is kept in your files; it shows once you are connected.`} />;
	if (current.failed) return <Placeholder tile={tile} text={`${label} could not be loaded.`} />;
	if (!current.link) return <Placeholder tile={tile} text={`Loading the ${noun}…`} />;
	const { until } = current.link;
	return (
		<MediaElement
			type={type}
			src={current.link.url}
			label={label}
			tile={tile}
			onError={() => {
				forgetLink(owner, account, path);
				// step: a link that ran out is minted again (no link, no failure: the effect asks); one that failed fresh is the failure
				setState({ path, owner, account, link: null, failed: afterLinkError(until, Date.now()) === 'failed' });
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
	const value = item.value;
	// The sources that failed, kept for the value they failed for: when this slot is reused for another value, that
	// value's sources get their own tries, and so does this one when it is handed back later.
	const [failed, setFailed] = useState<{ of: MediaValue; srcs: readonly string[] }>({ of: value, srcs: [] });
	const tried = sameSources(failed.of, value) ? failed.srcs : [];
	// step: a source that no longer loads gives way to the next: the inline bytes, then the stored file behind it
	const plan = mediaSourceOf(value, Date.now(), tried);

	if (plan.kind === 'resolve') return <StoredMedia type={item.type} path={plan.path} label={label} noun={noun} tile={tile} resolveUrl={resolveUrl} />;
	if (plan.kind === 'expired') return <Placeholder tile={tile} text={`The link to ${name ?? `this ${noun}`} has expired.`} />;
	if (plan.kind === 'failed') return <Placeholder tile={tile} text={`${label} could not be shown.`} />;
	const { src } = plan;
	return <MediaElement type={item.type} src={src} label={label} tile={tile} onError={() => setFailed((was) => ({ of: value, srcs: [...(sameSources(was.of, value) ? was.srcs : []), src] }))} />;
}
