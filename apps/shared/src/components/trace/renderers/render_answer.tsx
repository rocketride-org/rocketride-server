// =============================================================================
// Trace Renderer: Answer Lane
// =============================================================================

import { ReactElement } from 'react';
import { renderAnswerFields, summaryAnswerFields, AnswerFields } from './format_answer';

// =============================================================================
// TYPE GUARD
// =============================================================================

interface AnswerData {
	answers: AnswerFields;
}

/** True for `{answers: <an answer in any form the SDK reader reads>}`: an Answer's dump, a string, a JSON value. */
export function isAnswer(data: unknown): data is AnswerData {
	if (!data || typeof data !== 'object') return false;
	const d = data as Record<string, unknown>;
	if (d.answers === undefined || d.answers === null) return false;
	return true;
}

// =============================================================================
// SUMMARY
// =============================================================================

export function summaryAnswer(data: AnswerData): string {
	return summaryAnswerFields(data.answers);
}

// =============================================================================
// RENDERER
// =============================================================================

export function renderAnswer(data: AnswerData): ReactElement | null {
	return renderAnswerFields(data.answers);
}
