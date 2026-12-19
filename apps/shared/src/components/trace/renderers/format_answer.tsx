// =============================================================================
// Shared answer rendering — used by render_answer and render_invoke (LLM Ask output)
// =============================================================================

import { ReactElement } from 'react';
import { RS } from './styles';
import { JsonTree } from 'shared/components/json-tree';

/** One model call's token cost; the turn total carries a breakdown of these. */
export interface TokenCall {
	input?: number;
	output?: number;
	cache_read?: number;
	cache_creation?: number;
	model?: string;
}

/** Per-turn token usage: scalar totals plus a per-call breakdown for many-call turns. */
export interface TokenUsage {
	input?: number;
	output?: number;
	cache_read?: number;
	cache_creation?: number;
	model?: string;
	calls?: number;
	breakdown?: TokenCall[];
}

export interface AnswerFields {
	answer?: string | Record<string, unknown> | unknown[];
	expectJson?: boolean;
	tokens?: TokenUsage;
	/** Set instead of `answer` when the model call or agent run failed. */
	error?: { code?: string; message?: string };
}

/** The codes an answer's error can have (AnswerError in the client). */
const ANSWER_ERROR_CODES: ReadonlySet<string> = new Set(['tools_unsupported', 'invalid_request', 'provider_error']);

/**
 * Whether an `answers` entry is a failed model call or agent run: `{ error: { code, message } }`
 * with a string message and a known code. A JSON answer that only has an `error` field is not one.
 */
export function isAnswerErrorEntry(v: unknown): v is { error: { code: string; message: string } } {
	const e = v !== null && typeof v === 'object' ? (v as { error?: unknown }).error : undefined;
	if (e === null || typeof e !== 'object') return false;
	const { code, message } = e as Record<string, unknown>;
	return typeof message === 'string' && typeof code === 'string' && ANSWER_ERROR_CODES.has(code);
}

/** Short summary string for the collapsed row — first line of the answer, or the failure. */
export function summaryAnswerFields(a: AnswerFields | null | undefined): string {
	let s: string;
	if (a?.error) s = `Failed: ${a.error.message ?? a.error.code ?? ''}`;
	else if (!a?.answer) return '';
	else s = typeof a.answer === 'string' ? a.answer : JSON.stringify(a.answer);
	return s.length > 60 ? s.slice(0, 60) + '\u2026' : s;
}

/** Render an Answer payload using the shared format. */
export function renderAnswerFields(a: AnswerFields | null | undefined): ReactElement | null {
	if (!a) return null;

	const answer = a.answer;
	const isStringAnswer = typeof answer === 'string';

	// If flagged as JSON string, try to parse for the tree view
	let parsedJson: unknown = null;
	if (isStringAnswer && a.expectJson) {
		try {
			parsedJson = JSON.parse(answer as string);
		} catch {
			/* render as plain text */
		}
	} else if (!isStringAnswer && answer != null) {
		parsedJson = answer;
	}
	const isJson = parsedJson !== null;

	// Only the scalar totals render here. Each model call carries its own usage on
	// its own invoke row, so repeating the whole breakdown under the answer is noise
	// (an 11-call agent run listed 11 blocks). `breakdown` is dropped, not rendered.
	const tokenScalars = a.tokens ? Object.entries(a.tokens).filter(([k]) => k !== 'breakdown') : [];

	return (
		<div>
			{a.error && (
				<div style={RS.section}>
					<div style={RS.label}>Error{a.error.code ? ` (${a.error.code})` : ''}</div>
					<div style={RS.sectionContent}>
						<div style={{ ...RS.textBlock, borderLeft: '3px solid var(--rr-color-error)' }}>{a.error.message}</div>
					</div>
				</div>
			)}

			{answer != null && (
				<div style={RS.section}>
					<div style={RS.label}>Answer{isJson ? ' (JSON)' : ''}</div>
					<div style={RS.sectionContent}>
						{isJson ? (
							<JsonTree data={parsedJson} defaultExpanded={1} />
						) : (
							<>
								<div style={{ ...RS.textBlock, borderLeft: '3px solid var(--rr-chart-green)' }}>{answer as string}</div>
								<div style={{ fontSize: 10, color: 'var(--rr-text-secondary)', marginTop: 2 }}>
									{(answer as string).length.toLocaleString()} chars {'\u00B7'} ~{(answer as string).split(/\s+/).length} words
								</div>
							</>
						)}
					</div>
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
