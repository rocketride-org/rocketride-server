// =============================================================================
// Trace Renderer: Final-result media entry (shared by image/audio/video lanes)
// =============================================================================
//
// The response node emits one entry per media lane on END, in one of two shapes:
//   {mimeType, <lane>, metadata?}                        by value: base64 payload (the default)
//   {mimeType, path, url?, urlExpires?, metadata?}       by reference: a file in the caller's
//                                                        storage (.tmp/...) and, when the store
//                                                        gave one, a link to it
// where <lane> is 'image' | 'audio' | 'video'. This module recognises those shapes.
// Both go through the one normaliser (laneMediaValue) to the SDK's MediaValue and
// are drawn by the shell's MediaView, the same control an answer's media item draws with.

import { ReactElement } from 'react';
import { MediaView } from 'shell';
import { RS } from './styles';
import { isLaneReference, laneMediaName, laneMediaValue } from 'shared/utils/laneMedia';

export type MediaLane = 'image' | 'audio' | 'video';

export interface MediaResultData {
	/** The MIME type, in both shapes. */
	mimeType?: string;
	image?: string;
	audio?: string;
	video?: string;
	/** By reference: the file in the caller's storage. */
	path?: string;
	/** By reference: a link to the file, when the store gave one. */
	url?: string;
	/** By reference: when `url` expires (ISO 8601). */
	urlExpires?: string;
	/** Descriptor-derived provenance detail; a small nested dict, never the payload. */
	metadata?: Record<string, unknown>;
}

/**
 * True when `data` is a final-result media entry for `lane`: the by-value
 * `{mimeType, <lane>, metadata?}` or the by-reference
 * `{mimeType, path, url?, urlExpires?, metadata?}`.
 *
 * Distinct from the AVI stream-trace shape (`{action, mimeType, ...}`) and the
 * metadata shape (`{format, ...}`): those carry no `mimeType` + payload/path
 * pair, so the live-trace guards keep working unchanged.
 */
export function isMediaResult(data: unknown, lane: MediaLane): data is MediaResultData {
	if (!data || typeof data !== 'object') return false;
	if (isLaneReference(data)) return true;
	const d = data as Record<string, unknown>;
	return typeof d.mimeType === 'string' && typeof d[lane] === 'string';
}

/** A handful of human-useful scalar fields from the provenance metadata, capped. */
function metadataRows(metadata: Record<string, unknown>): ReactElement[] {
	const rows: ReactElement[] = [];
	for (const key of ['name', 'source_mime', 'width', 'height', 'size'] as const) {
		const value = metadata[key];
		if (value == null) continue;
		const text = typeof value === 'string' ? (value.length > 200 ? value.slice(0, 200) + '…' : value) : String(value);
		rows.push(
			<div style={RS.kvRow} key={key}>
				<span style={RS.kvKey}>{key === 'source_mime' ? 'Source' : key[0].toUpperCase() + key.slice(1)}</span>
				<span style={RS.kvVal}>{text}</span>
			</div>
		);
	}
	return rows;
}

/** Render the media through the shell's MediaView (by value or by reference); nothing for an entry with no payload. */
function renderElement(lane: MediaLane, data: MediaResultData): ReactElement | null {
	const value = laneMediaValue(lane, data);
	if (!value) return null;
	return (
		<>
			{value.path && (
				<div style={RS.kvRow}>
					<span style={RS.kvKey}>Path</span>
					<span style={RS.kvMono}>{value.path}</span>
				</div>
			)}
			<MediaView item={{ type: lane, value }} name={laneMediaName(data)} />
		</>
	);
}

/** Render a final-result media entry: a player plus provenance rows. */
export function renderMediaResult(lane: MediaLane, data: MediaResultData): ReactElement {
	return (
		<div>
			<div style={RS.kvRow}>
				<span style={RS.kvKey}>Type</span>
				<span style={RS.kvMono}>{data.mimeType}</span>
			</div>
			{data.metadata && metadataRows(data.metadata)}
			{renderElement(lane, data)}
		</div>
	);
}
