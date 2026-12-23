// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// HISTORY — TYPES (the record of one statement the user ran)
// =============================================================================
//
// The shared explorer history entry, with the statement text in `sql` and
// SQL's statement kinds. Every field ends up on disk: the statement text is
// stored AS TYPED, literal values included.
// =============================================================================

import type { HistoryEntryBase, HistoryOutcome } from 'shared/explorer';

export type { HistoryOutcome } from 'shared/explorer';

/**
 * What the statement was, by TEXT PATTERN — a lexical guess, not a promise
 * from the database.
 */
export type HistoryKind = 'read' | 'write' | 'ddl' | 'tx' | 'other';

/** One statement the user ran on one database. */
export interface HistoryEntry extends HistoryEntryBase<HistoryKind> {
	/** Every statement keeps its round trip and how it ended. */
	ms: number;
	outcome: HistoryOutcome;
	/** The statement text as typed (possibly truncated — see `truncated`). */
	sql: string;
}
