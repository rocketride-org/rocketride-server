// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Reading a pipeline's close body the way the Playground draws it. The
 * response node records each field it writes in `result_types` (key → lane
 * type) and every field is an array of items; these helpers turn that into
 * ordered lanes, read each `answers` entry through the SDK's one reader
 * (`readSavedAnswer`, over `Answer.fromEntry`, which knows the two forms this
 * release writes) into the pieces the Playground draws, draw a `text` or
 * `json` lane's entry as what it is, give a media item a source whether it
 * came back as a file-store link or as base64, and keep inline bytes out of
 * what a conversation saves. Pure functions, so node:test drives them directly.
 */

import { isJsonItem, isMediaItem, isTextItem, joinTextItems } from 'rocketride';
import type { Item, MediaItem } from 'rocketride';
import { formatBytes } from 'shell';
import type { ChatMessage } from 'shell';
import { isRecord, recordOfText } from 'shared/utils/jsonRecord';
import { base64Bytes, laneMediaValue } from 'shared/utils/laneMedia';
import { EARLIER_ANSWER_NOTICE, readSavedAnswer } from 'shared/utils/savedAnswer';
import { BODY_ANSWER } from './model';
import type { AnswerBodyData, ResultBody } from './model';

// =============================================================================
// LANES
// =============================================================================

/** One field of a close body. */
export interface ResultLane {
	/** The field name as returned. */
	key: string;
	/** Its lane type (`answers`, `text`, `documents`, `image`, …). */
	type: string;
	/** Its items, in order. */
	items: unknown[];
}

/**
 * The close body's fields in `result_types` order, each as a list of items.
 * A field `result_types` names but the body lacks is left out; a body with
 * no `result_types` has no lanes.
 *
 * @param result - The close body.
 * @returns The lanes.
 */
export function lanesOf(result: ResultBody | undefined | null): ResultLane[] {
	const types = (result?.result_types ?? null) as Record<string, string> | null;
	if (!result || !types || typeof types !== 'object') return [];
	const lanes: ResultLane[] = [];
	for (const [key, type] of Object.entries(types)) {
		const value = result[key];
		if (value === undefined || value === null) continue;
		lanes.push({ key, type: String(type), items: Array.isArray(value) ? value : [value] });
	}
	return lanes;
}

// =============================================================================
// ANSWERS
// =============================================================================

/**
 * One drawn piece of an answer, in the model's order: text (markdown), a
 * record of fields (a JSON object), a media item, the error a failed answer
 * carries, or the one notice line that stands for an answer the reader
 * refuses (one an earlier version saved).
 */
export type AnswerPiece = { kind: 'text'; text: string } | { kind: 'record'; record: Record<string, unknown> } | { kind: 'media'; item: MediaItem } | { kind: 'error'; message: string } | { kind: 'notice'; text: string };

/**
 * Pieces as drawn: a run that is one text holding one JSON object (JSON
 * written as text) reads as a record, as it always was.
 *
 * @param pieces - The pieces, in order.
 * @returns The pieces to draw.
 */
function asDrawn(pieces: AnswerPiece[]): AnswerPiece[] {
	const first = pieces[0];
	const only = pieces.length === 1 && first.kind === 'text' ? recordOfText(first.text) : null;
	return only ? [{ kind: 'record', record: only }] : pieces;
}

/**
 * One `answers` entry as the pieces the Playground draws, read through the
 * one reader: a failed answer is its error; otherwise its items in order,
 * with consecutive text items as one text, a JSON object as a record, a JSON
 * list as its JSON text, and images, audio and video as media. Tool calls,
 * tool results, reasoning and item types this version does not know are
 * skipped. An entry the reader refuses (one an earlier version saved) is the
 * one notice line, never drawn as if it were the answer.
 *
 * @param entry - The entry as returned or saved.
 * @returns The pieces, in order.
 */
export function answerPieces(entry: unknown): AnswerPiece[] {
	const answer = readSavedAnswer(entry);
	if (!answer) return [{ kind: 'notice', text: EARLIER_ANSWER_NOTICE }];
	if (answer.error) return [{ kind: 'error', message: answer.error.message }];

	const pieces: AnswerPiece[] = [];
	// step: only the drawn types, so a skipped item (a tool call, reasoning) does not split the text around it
	const drawn = answer.items().filter((item) => isTextItem(item) || isJsonItem(item) || isMediaItem(item));
	for (const item of joinTextItems(drawn)) {
		if (isTextItem(item)) pieces.push({ kind: 'text', text: item.value });
		else if (isJsonItem(item)) pieces.push(isRecord(item.value) ? { kind: 'record', record: item.value } : { kind: 'text', text: JSON.stringify(item.value) });
		else if (isMediaItem(item)) pieces.push({ kind: 'media', item });
	}
	return asDrawn(pieces);
}

/**
 * One entry of a lane that holds values, not answers (`text`, `json`), as the
 * pieces the Playground draws: a string as its text, an object as its record,
 * anything else as its JSON text. A text that is one JSON object reads as a
 * record, as an answer's does.
 *
 * @param entry - The entry as returned or saved.
 * @returns The pieces, in order.
 */
export function valuePieces(entry: unknown): AnswerPiece[] {
	if (typeof entry === 'string') return asDrawn([{ kind: 'text', text: entry }]);
	if (isRecord(entry)) return [{ kind: 'record', record: entry }];
	return [{ kind: 'text', text: entry === undefined || entry === null ? '' : JSON.stringify(entry) }];
}

/**
 * One entry of a lane as the pieces the Playground draws: an `answers`
 * entry through {@link answerPieces}, any other lane's (`json`, `text`) as
 * the value it is ({@link valuePieces}), so a `json` lane's object is the
 * record as returned even when its keys look like an Answer's.
 *
 * @param type - The lane type.
 * @param entry - The entry as returned or saved.
 * @returns The pieces, in order.
 */
export function lanePieces(type: string, entry: unknown): AnswerPiece[] {
	return type === 'answers' ? answerPieces(entry) : valuePieces(entry);
}

/**
 * The record of a lane whose entries are each one record, else null — used
 * to lay several files' answers out as one table.
 *
 * @param items - A lane's entries.
 * @param type - The lane type (`answers` or `json`), read by {@link lanePieces}.
 * @returns The first record, or null when any entry is anything but one record.
 */
export function firstRecord(items: unknown[], type: string): Record<string, unknown> | null {
	let first: Record<string, unknown> | null = null;
	for (const item of items) {
		const pieces = lanePieces(type, item);
		const only = pieces[0];
		if (pieces.length !== 1 || only.kind !== 'record') return null;
		first ??= only.record;
	}
	return first;
}

/**
 * A field value as a short display string: scalars as they are, an array as
 * "N items", an object as JSON.
 *
 * @param value - The value as returned.
 * @returns The display string.
 */
export function cellText(value: unknown): string {
	if (value === null || value === undefined) return '';
	if (Array.isArray(value)) return value.length === 1 ? '1 item' : `${value.length} items`;
	if (typeof value === 'object') return JSON.stringify(value);
	return String(value);
}

// =============================================================================
// MEDIA
// =============================================================================

/**
 * A media lane's entry as the media item the shell's MediaView draws, so it is
 * drawn by the same code as an answer's media item. Both entry shapes the
 * response node writes are read by the one normaliser (`laneMediaValue`): by
 * value (`{mimeType, <lane>: <base64 or link>}`) and by reference
 * (`{mimeType, path, url?, urlExpires?}`). Null when the entry carries
 * nothing to show, or the lane is not a media lane.
 *
 * @param lane - The media lane (`image`, `audio`, `video`).
 * @param item - The entry as returned.
 * @returns The media item, or null.
 */
export function laneMediaItem(lane: string, item: unknown): MediaItem | null {
	if (lane !== 'image' && lane !== 'audio' && lane !== 'video') return null;
	const value = laneMediaValue(lane, item);
	return value ? { type: lane, value } : null;
}

// =============================================================================
// DOCUMENTS
// =============================================================================

/** A document passage as drawn. */
export interface DocumentPassage {
	/** The file it came from (the base name of `metadata.parent`). */
	file: string;
	/** Its text. */
	text: string;
	/** Its chunk number, when returned. */
	chunk?: number | string;
	/** Its score, when returned. */
	score?: number;
}

/**
 * A `documents` item as a passage.
 *
 * @param item - The item as returned (`Doc.toDict()`).
 * @returns The passage.
 */
export function readDocument(item: unknown): DocumentPassage {
	const rec = isRecord(item) ? item : {};
	const metadata = isRecord(rec.metadata) ? rec.metadata : {};
	const parent = typeof metadata.parent === 'string' ? metadata.parent : typeof metadata.objectName === 'string' ? metadata.objectName : '';
	const file = parent.split(/[\\/]/).pop() || parent || 'document';
	const chunk = typeof metadata.chunkId === 'number' || typeof metadata.chunkId === 'string' ? metadata.chunkId : undefined;
	return {
		file,
		text: typeof rec.page_content === 'string' ? rec.page_content : '',
		chunk,
		score: typeof rec.score === 'number' ? rec.score : undefined,
	};
}

// =============================================================================
// PLAIN TEXT
// =============================================================================

/**
 * A close body's answer as plain text, for a message's fallback `text` and
 * for the next question's history: the text lanes and the answers' text and
 * records joined. Media, errors and the notice for an answer an earlier
 * version saved are not text, so no inline bytes, and nothing that is not
 * the answer, reach the copy text or the next question.
 *
 * @param result - The close body.
 * @returns The text ('' when the answer carries none).
 */
export function plainTextOf(result: ResultBody | undefined | null): string {
	const parts: string[] = [];
	for (const lane of lanesOf(result)) {
		if (lane.type !== 'answers' && lane.type !== 'text') continue;
		for (const item of lane.items) {
			for (const piece of lanePieces(lane.type, item)) {
				if (piece.kind === 'text') parts.push(piece.text);
				else if (piece.kind === 'record') parts.push(JSON.stringify(piece.record));
			}
		}
	}
	return parts.join('\n\n');
}

// =============================================================================
// SAVED CONVERSATION
// =============================================================================

/** The noun each media type is called by in the saved stand-in line. */
const MEDIA_NOUNS: Record<MediaItem['type'], string> = { image: 'An image', audio: 'An audio clip', video: 'A video' };

/**
 * One item as a saved conversation keeps it: a media item without its inline
 * bytes. One with a stored path or a link keeps those; one that came back only
 * inline becomes a line of text saying what was there.
 *
 * @param item - The item.
 * @returns The item to save.
 */
function storedItem(item: Item): Item {
	if (!isMediaItem(item) || item.value.data === undefined) return item;
	const { data, ...kept } = item.value;
	if (kept.path || kept.url) return { ...item, value: kept };
	return { type: 'text', value: `\n\n*${MEDIA_NOUNS[item.type]} (${kept.mimeType}, ${formatBytes(base64Bytes(data))}) was shown here; it came back inline and is not kept with the saved conversation.*\n\n` };
}

/**
 * One `answers` entry as a saved conversation keeps it: unchanged unless a
 * media item in it carries inline bytes, else the Answer's wire form with
 * those bytes left out (see {@link storedItem}). Read back through the same
 * reader as any entry.
 *
 * @param entry - The entry as returned.
 * @returns The entry to save.
 */
function storedEntry(entry: unknown): unknown {
	const answer = readSavedAnswer(entry);
	// Not an answer the reader knows, so it holds no media item to strip: it is saved as it came
	if (!answer) return entry;
	if (!answer.media().some((item) => item.value.data !== undefined)) return entry;
	const dict = answer.toDict();
	return { ...dict, answer: dict.answer.map(storedItem) };
}

/**
 * A close body as a saved conversation keeps it: every `answers` entry
 * through {@link storedEntry}, so no media item is saved with its inline
 * bytes. The body is returned as it is when nothing in it changes.
 *
 * @param result - The close body.
 * @returns The body to save.
 */
export function withoutInlineMedia(result: ResultBody | undefined): ResultBody | undefined {
	const types = result?.result_types;
	if (!result || !isRecord(types)) return result;
	let out: ResultBody | null = null;
	for (const [key, type] of Object.entries(types)) {
		const value = result[key];
		if (type !== 'answers' || value === undefined || value === null) continue;
		const entries = Array.isArray(value) ? value : [value];
		const kept = entries.map(storedEntry);
		if (kept.every((entry, i) => entry === entries[i])) continue;
		out ??= { ...result };
		out[key] = Array.isArray(value) ? kept : kept[0];
	}
	return out ?? result;
}

/**
 * A conversation's rows as they are saved: each answer's result, and each of
 * its files' results, without inline media bytes (see {@link withoutInlineMedia}).
 * The rows on screen keep them; only the saved copy leaves them out.
 *
 * @param rows - The rows as shown.
 * @returns The rows to save.
 */
export function storedRows(rows: ChatMessage[]): ChatMessage[] {
	return rows.map((row) => {
		if (row.body?.kind !== BODY_ANSWER || !row.body.data) return row;
		const data = row.body.data as AnswerBodyData;
		const result = withoutInlineMedia(data.result);
		let filesChanged = false;
		const files = data.files?.map((file) => {
			const kept = withoutInlineMedia(file.result);
			if (kept === file.result) return file;
			filesChanged = true;
			return { ...file, result: kept };
		});
		if (result === data.result && !filesChanged) return row;
		return { ...row, body: { ...row.body, data: { ...data, ...(result === data.result ? {} : { result }), ...(filesChanged ? { files } : {}) } } };
	});
}
