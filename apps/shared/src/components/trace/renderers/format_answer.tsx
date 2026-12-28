// =============================================================================
// Shared answer rendering — used by render_answer and render_invoke (LLM Ask output)
// =============================================================================
//
// An answer is read through the SDK's one reader (Answer.fromEntry), which knows
// the two forms this release writes: the items form and the turn entry. Its items
// are drawn in the model's order (text, JSON, media, tool calls, tool results,
// reasoning), then its error and its tokens. A media item never shows its inline
// bytes: `data` is replaced by its size, and the preview draws from the item's link
// or stored file only. An answer the reader refuses (one a trace kept from an
// earlier version) is one notice line, never drawn as if it were the answer.

import { ReactElement } from 'react';
import { isJsonItem, isKnownItem, isMediaItem, isReasoningItem, isTextItem, isToolCallItem, isToolResultItem, joinTextItems } from 'rocketride';
import type { Item, MediaItem } from 'rocketride';
import { Banner, MediaView, formatBytes } from 'shell';
import { RS } from './styles';
import { JsonTree } from 'shared/components/json-tree';
import { base64Bytes } from 'shared/utils/laneMedia';
import { EARLIER_ANSWER_NOTICE, readSavedAnswer } from 'shared/utils/savedAnswer';

/** An answer as a trace carries it: an Answer's dump (`model_dump()`), read by {@link readSavedAnswer}. */
export type AnswerFields = unknown;

/** The label each media item type is drawn under. */
const MEDIA_LABELS: Record<MediaItem['type'], string> = { image: 'Image', audio: 'Audio', video: 'Video' };

/** Short summary string for the collapsed row — first line of the answer, its error, or its media. */
export function summaryAnswerFields(a: AnswerFields): string {
	if (a === undefined || a === null) return '';
	const answer = readSavedAnswer(a);
	if (!answer) return EARLIER_ANSWER_NOTICE;
	if (answer.error) return `Error: ${answer.error.message}`;
	const text = answer.getText();
	if (text) return text.length > 60 ? text.slice(0, 60) + '…' : text;
	const media = answer.media();
	if (media.length > 0) return media.length === 1 ? MEDIA_LABELS[media[0].type] : `${media.length} media items`;
	return '';
}

/**
 * One media item without its bytes: its type, where it is (path, link and
 * expiry), its inline size in place of `data`, and a preview drawn from the
 * link or the stored file only.
 *
 * @param item - The media item.
 * @returns The rows and preview.
 */
function renderMediaItem(item: MediaItem): ReactElement {
	const { mimeType, path, url, urlExpires, data } = item.value;
	const preview = path || url ? { ...item, value: { mimeType, ...(path ? { path } : {}), ...(url ? { url } : {}), ...(urlExpires ? { urlExpires } : {}) } } : null;
	return (
		<>
			<div style={RS.kvRow}>
				<span style={RS.kvKey}>Type</span>
				<span style={RS.kvMono}>{mimeType}</span>
			</div>
			{path && (
				<div style={RS.kvRow}>
					<span style={RS.kvKey}>Path</span>
					<span style={RS.kvMono}>{path}</span>
				</div>
			)}
			{url && (
				<div style={RS.kvRow}>
					<span style={RS.kvKey}>Link</span>
					<span style={RS.kvMono}>{url.length > 120 ? url.slice(0, 120) + '…' : url}</span>
				</div>
			)}
			{urlExpires && (
				<div style={RS.kvRow}>
					<span style={RS.kvKey}>Expires</span>
					<span style={RS.kvVal}>{urlExpires}</span>
				</div>
			)}
			{data !== undefined && (
				<div style={RS.kvRow}>
					<span style={RS.kvKey}>Inline</span>
					<span style={RS.kvVal}>{formatBytes(base64Bytes(data))}</span>
				</div>
			)}
			{preview && <MediaView item={preview} />}
		</>
	);
}

/**
 * One item of an answer as a labelled section; a text item is a whole run of
 * the answer's text (see {@link renderAnswerFields}).
 *
 * @param item - The item.
 * @param key - The React key.
 * @returns The section.
 */
function renderItem(item: Item, key: number): ReactElement | null {
	const section = (label: string, body: ReactElement) => (
		<div key={key} style={RS.section}>
			<div style={RS.label}>{label}</div>
			<div style={RS.sectionContent}>{body}</div>
		</div>
	);
	if (isTextItem(item)) {
		return section(
			'Answer',
			<>
				<div style={{ ...RS.textBlock, borderLeft: '3px solid var(--rr-chart-green)' }}>{item.value}</div>
				<div style={{ fontSize: 10, color: 'var(--rr-text-secondary)', marginTop: 2 }}>
					{item.value.length.toLocaleString()} chars {'·'} ~{item.value.split(/\s+/).length} words
				</div>
			</>
		);
	}
	if (isJsonItem(item)) return section('Answer (JSON)', <JsonTree data={item.value} defaultExpanded={1} />);
	if (isMediaItem(item)) return section(MEDIA_LABELS[item.type], renderMediaItem(item));
	if (isToolCallItem(item)) return section(`Tool call: ${item.value.name}`, <JsonTree data={{ id: item.value.id, args: item.value.args }} defaultExpanded={1} />);
	if (isToolResultItem(item)) return section(item.value.isError ? 'Tool result (failed)' : 'Tool result', <div style={RS.textBlock}>{item.value.content}</div>);
	if (isReasoningItem(item)) return item.value.text ? section('Reasoning', <div style={{ ...RS.textBlock, fontStyle: 'italic' }}>{item.value.text}</div>) : null;
	return null;
}

/** Render an Answer payload using the shared format. */
export function renderAnswerFields(a: AnswerFields): ReactElement | null {
	if (a === undefined || a === null) return null;
	const answer = readSavedAnswer(a);

	// step: an entry the reader refuses is one notice line, not the entry drawn as if it were the answer
	if (!answer) return <Banner variant="info">{EARLIER_ANSWER_NOTICE}</Banner>;

	// Only the scalar totals render here. Each model call carries its own usage on
	// its own invoke row, so repeating the whole breakdown under the answer is noise
	// (an 11-call agent run listed 11 blocks). `breakdown` is dropped, not rendered.
	const tokenScalars = answer.tokens ? Object.entries(answer.tokens).filter(([k]) => k !== 'breakdown') : [];

	return (
		<div>
			{/* Consecutive text items as one run; item types this version does not know are skipped and split no run */}
			{joinTextItems(answer.items().filter(isKnownItem)).map(renderItem)}

			{answer.error && (
				<div style={RS.section}>
					<div style={RS.label}>Error</div>
					<div style={RS.sectionContent}>
						<div style={{ ...RS.textBlock, borderLeft: '3px solid var(--rr-color-error)' }}>
							{answer.error.code}: {answer.error.message}
						</div>
					</div>
				</div>
			)}

			{answer.stopReason && answer.stopReason !== 'end_turn' && (
				<div style={RS.kvRow}>
					<span style={RS.kvKey}>Stop reason</span>
					<span style={RS.kvMono}>{answer.stopReason}</span>
				</div>
			)}

			{tokenScalars.length > 0 && (
				<div style={RS.section}>
					<div style={RS.label}>Tokens</div>
					<div style={RS.sectionContent}>
						<div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
							{tokenScalars.map(([k, v]) => (
								<div key={k} style={{ backgroundColor: 'var(--rr-bg-paper)', border: '1px solid var(--rr-border)', borderRadius: 4, padding: '4px 10px', display: 'flex', flexDirection: 'column', alignItems: 'center', minWidth: 55 }}>
									<span style={{ fontFamily: 'monospace', fontSize: 14, fontWeight: 700, color: 'var(--rr-brand)' }}>{typeof v === 'number' ? v.toLocaleString() : String(v)}</span>
									<span style={{ fontSize: 8, color: 'var(--rr-text-secondary)', textTransform: 'uppercase' }}>{k.replace(/_/g, ' ')}</span>
								</div>
							))}
						</div>
					</div>
				</div>
			)}
		</div>
	);
}
