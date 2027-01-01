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

/** True for a trace step holding `answers` (an Answer's dump; one the reader refuses is drawn as the earlier-version notice). */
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
