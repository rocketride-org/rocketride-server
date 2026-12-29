// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * jsonRecord — telling a JSON object (a record of fields) from every other
 * value, and from text that holds one. The trace and the Playground both read
 * an answer that is one JSON object written as text as a record; this is the
 * one rule they read it by.
 */

/**
 * Whether a value is a plain object (not an array, not null).
 *
 * @param value - Any value.
 * @returns True for a plain object.
 */
export function isRecord(value: unknown): value is Record<string, unknown> {
	return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * The record a text holds when the whole text (trimmed) is one JSON object, else null.
 *
 * @param text - The text.
 * @returns The record, or null.
 */
export function recordOfText(text: string): Record<string, unknown> | null {
	const trimmed = text.trim();
	if (!trimmed.startsWith('{') || !trimmed.endsWith('}')) return null;
	try {
		const parsed: unknown = JSON.parse(trimmed);
		return isRecord(parsed) ? parsed : null;
	} catch {
		// Not JSON after all: it is text
		return null;
	}
}
