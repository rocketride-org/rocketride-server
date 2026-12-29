// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * LaneView — one lane of one answer, drawn by its type: an answer's items in
 * order (a field table for a record, markdown for text, the shell's MediaView
 * for an image, audio or video, the error of a failed answer), "From …" chips
 * with passages for documents, a gallery for media (a link or base64), a
 * table, the question text, and Raw JSON for a lane type the Playground does
 * not know. One renderer per lane type, never one per agent.
 */

import React, { useState, type CSSProperties } from 'react';
import { Banner, Button, LabelValue, MarkdownRenderer, MediaView, commonStyles } from 'shell';
import { JsonTree } from 'shared/components/json-tree/JsonTree';
import { isRecord } from 'shared/utils/jsonRecord';
import { laneMediaName } from 'shared/utils/laneMedia';
import { friendlyName } from '../../core/friendly';
import { cellText, laneMediaItem, lanePieces, readDocument } from '../../core/results';
import type { ResultLane } from '../../core/results';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	block: {
		marginTop: 4,
	} as CSSProperties,
	fieldTable: {
		display: 'flex',
		flexDirection: 'column',
		gap: 2,
		marginTop: 4,
	} as CSSProperties,
	sources: {
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 6,
		marginTop: 8,
		fontSize: 11.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	passage: {
		marginTop: 8,
		padding: '8px 10px',
		borderLeft: '2px solid var(--rr-border)',
		fontSize: 12.5,
		color: 'var(--rr-text-secondary)',
		whiteSpace: 'pre-wrap',
	} as CSSProperties,
	passageMeta: {
		...commonStyles.textMuted,
		fontSize: 11,
		marginBottom: 4,
	} as CSSProperties,
	gallery: {
		display: 'grid',
		gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))',
		gap: 10,
		marginTop: 4,
	} as CSSProperties,
	mediaGone: {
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
	caption: {
		...commonStyles.textEllipsis,
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
		marginTop: 3,
	} as CSSProperties,
	sentence: {
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	error: {
		color: 'var(--rr-color-error)',
	} as CSSProperties,
};

// =============================================================================
// TYPES
// =============================================================================

/** Props for {@link LaneView}. */
export interface ILaneViewProps {
	/** The lane. */
	lane: ResultLane;
	/** Simple view: friendly names, no chunk numbers. */
	simple: boolean;
	/** The agent's name, for sentences. */
	agentName: string;
	/** A caption for media items (the file they came from), when there are several files. */
	caption?: string;
}

// =============================================================================
// PIECES
// =============================================================================

/**
 * A record as label/value rows: keys friendly in Simple, as returned in Advanced.
 *
 * @param props - The record and the view.
 * @returns The rows.
 */
export const FieldTable: React.FC<{ record: Record<string, unknown>; simple: boolean }> = ({ record, simple }) => (
	<div style={styles.fieldTable}>
		{Object.entries(record).map(([key, value]) => (
			<LabelValue key={key} label={simple ? friendlyName(key) : key}>
				{cellText(value)}
			</LabelValue>
		))}
	</div>
);

/**
 * One media lane entry (by value or by reference) through the shell's
 * MediaView, the same code an answer's media item draws with, or a sentence
 * when it carries nothing to show.
 *
 * @param props - The lane, the item and its caption.
 * @returns The item.
 */
const LaneMedia: React.FC<{ lane: string; item: unknown; caption?: string }> = ({ lane, item, caption }) => {
	const media = laneMediaItem(lane, item);
	const name = laneMediaName(item) ?? caption;
	return (
		<div>
			{media ? <MediaView item={media} name={name} tile /> : <div style={styles.mediaGone}>{`${name ?? 'This file'} can't be shown here.`}</div>}
			{caption && <div style={styles.caption}>{caption}</div>}
		</div>
	);
};

/**
 * One `answers` or `json` entry's pieces in order (lanePieces): a field
 * table for a record, markdown for text, the shell's MediaView for media,
 * a failed answer's error, and one notice line for an answer an earlier
 * version saved.
 *
 * @param props - The lane type, the entry and the view.
 * @returns The entry.
 */
const AnswerEntry: React.FC<{ type: string; entry: unknown; simple: boolean }> = ({ type, entry, simple }) => (
	<>
		{lanePieces(type, entry).map((piece, i) => {
			switch (piece.kind) {
				case 'record':
					return <FieldTable key={i} record={piece.record} simple={simple} />;
				case 'media':
					return <MediaView key={i} item={piece.item} />;
				case 'error':
					return (
						<div key={i} style={styles.error}>
							{piece.message}
						</div>
					);
				case 'notice':
					return (
						<Banner key={i} variant="info">
							{piece.text}
						</Banner>
					);
				default:
					return <MarkdownRenderer key={i} content={piece.text} untrusted />;
			}
		})}
	</>
);

/**
 * Documents as "From <files>" chips; a chip shows its passages.
 *
 * @param props - The items and the view.
 * @returns The documents.
 */
const Documents: React.FC<{ items: unknown[]; simple: boolean }> = ({ items, simple }) => {
	const passages = items.map(readDocument);
	const files = [...new Set(passages.map((p) => p.file))];
	const [open, setOpen] = useState<string | null>(null);
	return (
		<div>
			<div style={styles.sources}>
				From
				{files.map((file) => (
					<Button key={file} variant={open === file ? 'secondary' : 'ghost'} mini pressed={open === file} onClick={() => setOpen(open === file ? null : file)}>
						{file}
					</Button>
				))}
			</div>
			{open &&
				passages
					.filter((p) => p.file === open)
					.map((p, i) => (
						<div key={i} style={styles.passage}>
							{!simple && (p.chunk !== undefined || p.score !== undefined) && (
								<div style={styles.passageMeta}>
									{p.chunk !== undefined ? `Chunk ${p.chunk}` : ''}
									{p.chunk !== undefined && p.score !== undefined ? ' · ' : ''}
									{p.score !== undefined ? `Score ${p.score.toFixed(2)}` : ''}
								</div>
							)}
							{p.text}
						</div>
					))}
		</div>
	);
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders one lane of one answer.
 *
 * @param props - {@link ILaneViewProps}.
 * @returns The lane.
 */
export const LaneView: React.FC<ILaneViewProps> = ({ lane, simple, agentName, caption }) => {
	switch (lane.type) {
		case 'answers':
		case 'json':
			return (
				<div style={styles.block}>
					{lane.items.map((item, i) => (
						<AnswerEntry key={i} type={lane.type} entry={item} simple={simple} />
					))}
				</div>
			);
		case 'text':
		case 'table':
			return <MarkdownRenderer content={lane.items.map((item) => (typeof item === 'string' ? item : JSON.stringify(item))).join('\n\n')} untrusted />;
		case 'documents':
			return <Documents items={lane.items} simple={simple} />;
		case 'image':
		case 'audio':
		case 'video':
			return (
				<div style={styles.gallery}>
					{lane.items.map((item, i) => (
						<LaneMedia key={i} lane={lane.type} item={item} caption={caption} />
					))}
				</div>
			);
		case 'questions':
			return (
				<div style={styles.block}>
					{lane.items.map((item, i) => {
						const questions = isRecord(item) && Array.isArray(item.questions) ? item.questions : [];
						return <div key={i}>{questions.map((q) => (isRecord(q) && typeof q.text === 'string' ? q.text : '')).join(' ')}</div>;
					})}
				</div>
			);
		default:
			return simple ? <div style={styles.sentence}>{agentName} sent back something this page can't show. Download keeps it.</div> : <JsonTree data={lane.items} defaultExpanded={1} />;
	}
};

/**
 * The tab label for a lane type ("Answers", "Images").
 *
 * @param type - The lane type.
 * @returns The label.
 */
export function laneLabel(type: string): string {
	const words: Record<string, string> = { image: 'Images', audio: 'Audio', video: 'Video', answers: 'Answers', text: 'Text', documents: 'Documents', table: 'Tables', json: 'JSON', questions: 'Questions' };
	return words[type] ?? friendlyName(type);
}
