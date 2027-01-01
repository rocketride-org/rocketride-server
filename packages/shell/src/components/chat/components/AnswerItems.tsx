// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * AnswerItems — an answer's items inside a chat bubble, in the model's order:
 * text through the markdown renderer (consecutive text items as one piece, so
 * markdown split across items still reads), JSON as a JSON code block, and
 * images, audio and video through the shell's MediaView. Tool calls, tool
 * results, reasoning and item types this version does not know are not part
 * of the chat's answer and are skipped.
 */

import React from 'react';
import { isJsonItem, isMediaItem, isTextItem, joinTextItems, type Item, type MediaItem } from 'rocketride';
import { MarkdownRenderer } from './MarkdownRenderer';
import { MediaView } from '../../media/MediaView';

// =============================================================================
// PIECES
// =============================================================================

/** One drawn piece of an answer: text (markdown) or a media item. */
export type AnswerPiece = { kind: 'text'; text: string } | { kind: 'media'; item: MediaItem };

/**
 * An answer's items as the pieces the chat draws, in order: consecutive text
 * items joined into one piece, a JSON item as a JSON code block, a media item
 * as itself. Every other item is skipped.
 *
 * @param items - The answer's items.
 * @returns The pieces.
 */
export function answerPieces(items: readonly Item[]): AnswerPiece[] {
	const pieces: AnswerPiece[] = [];
	// step: only the drawn types, so a skipped item (a tool call, reasoning) does not split the text around it
	const drawn = items.filter((item) => isTextItem(item) || isJsonItem(item) || isMediaItem(item));
	for (const item of joinTextItems(drawn)) {
		if (isTextItem(item)) {
			if (item.value.trim() !== '') pieces.push({ kind: 'text', text: item.value });
		} else if (isJsonItem(item)) {
			// A JSON item stands alone as its own block, never glued to the text around it
			pieces.push({ kind: 'text', text: '```json\n' + JSON.stringify(item.value, null, 2) + '\n```' });
		} else if (isMediaItem(item)) {
			pieces.push({ kind: 'media', item });
		}
	}
	return pieces;
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link AnswerItems}. */
export interface AnswerItemsProps {
	/** The answer's items, in the model's order. */
	items: readonly Item[];
	/** The host styles its own text (the transcript look); passed to the markdown renderer. */
	inheritText?: boolean;
}

/**
 * Draws an answer's items in order.
 *
 * @param props - {@link AnswerItemsProps}.
 * @returns The drawn answer.
 */
export const AnswerItems: React.FC<AnswerItemsProps> = ({ items, inheritText }) => (
	<>
		{/* The index is the key: items carry no id, and the pieces are drawn in the answer's own order and never reordered. An answer only grows at its end, and an item the list leaves out (a tool call, reasoning) never splits the text around it, so a piece keeps its index once drawn */}
		{answerPieces(items).map((piece, i) => (piece.kind === 'text' ? <MarkdownRenderer key={i} content={piece.text} untrusted inheritText={inheritText} /> : <MediaView key={i} item={piece.item} />))}
	</>
);
