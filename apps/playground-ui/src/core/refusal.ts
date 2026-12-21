// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What a failed request says in its bubble: one plain sentence, and for a
 * request refused because nodes have no connection they may use
 * (`TASK_AUTH_REQUIRED`), one line per node in the server's words with the
 * one action that opens the shell's connection screen for it. A request
 * refused only because its uses wait for their owner's answer offers one
 * button instead, which opens the shell's consent dialog on the question the
 * refusal carried, and the request is sent again once the dialog allowed it.
 *
 * Pure: the action and the sentence come from the canvas's connection rules,
 * so the bubble and the canvas offer the same action for the same reason.
 */

import { connectionWithType } from 'shell';
import type { ChatMessage, ConnectionPaneRequest } from 'shell';
import type { ConsentQuestion } from 'rocketride';
import type { MissingEntry } from 'shared/tools/pipelines/authRequired';
import { TASK_AUTH_REQUIRED } from 'shared/tools/pipelines/authRequired';
import { isConsentReason, refusalDialogOf, sentenceOf } from 'shared/tools/pipelines/authRequired';
import { connectionActionOf } from 'shared/tools/pipelines/connectionCheck';
import { BODY_ANSWER, BODY_UPLOAD } from './model';
import type { AnswerBodyData } from './model';

// =============================================================================
// TYPES
// =============================================================================

/** One node of a refusal, as its bubble shows it. */
export interface IRefusalLine {
	/** The node's component id. */
	node: string;
	/** The node's title as the server gives it, else its id. */
	title: string;
	/** The connection type's display name. */
	label: string;
	/** The words after the title: ` · <label>`, or ` connection` when the title is the label (the shell's `connectionWithType`). */
	after: string;
	/** Why it cannot run: the server's sentence, as a sentence. */
	sentence: string;
	/** The one action that opens the connection screen for it, or null when there is none to open. */
	action: { label: string; request: ConnectionPaneRequest } | null;
}

// =============================================================================
// RULES
// =============================================================================

/**
 * The plain-words sentence for a failed request (Simple shows only this). A
 * refusal that lists nodes with a connection problem says only that the
 * agent could not answer: the lines beneath it say why. A refusal whose uses
 * wait for their owner's answer says how many, and, once an admin was asked,
 * when and of whom.
 *
 * @param data - The answer.
 * @param agentName - The agent's name.
 * @returns The sentence.
 */
export function failureSentence(data: Pick<AnswerBodyData, 'code' | 'error' | 'missing' | 'consent' | 'waiting'>, agentName: string): string {
	const consent = consentActionOf(data);
	if (consent) return data.waiting ? `${consentSentence(consent.question, agentName)} ${data.waiting}` : consentSentence(consent.question, agentName);
	if (data.code === TASK_AUTH_REQUIRED && connectionNodesOf(data).length > 0) return `${agentName} could not answer:`;
	if (data.code === 'SUBSCRIPTION_REQUIRED') return `${agentName} needs a subscription. Subscribe in the store, then send again.`;
	if (data.code === 'OUT_OF_CREDITS') return `Your organization is out of credits, so ${agentName} couldn't run. An organization admin can add credits.`;
	if (data.code === 'TASK_NOT_REGISTERED' || data.code === 'permission_denied') return "This agent isn't available to you. It may have been removed, or it isn't shared with you.";
	return `${agentName} couldn't answer: ${data.error ?? 'the request failed'}`;
}

/**
 * The action that fixes one node: the canvas's rule (`connectionActionOf`),
 * except for a node that names no connection.
 * Its fix is in the pipeline, which the Playground does not edit, so a
 * connection added here would not reach it.
 *
 * @param node - The node.
 * @param editable - The ids of the connections the person may edit.
 * @returns The action, or null.
 */
function actionOf(node: MissingEntry, editable: ReadonlySet<string>): IRefusalLine['action'] {
	if (node.reason === 'no_connection_name') return null;
	const connection = node.credentialId ? { id: node.credentialId, canEdit: editable.has(node.credentialId) } : undefined;
	return connectionActionOf({ reason: node.reason, ...(connection ? { connection } : {}) }, node.type, node.name);
}

/**
 * The lines a refused request shows under its sentence: one per node the
 * refusal names for a connection problem, each with its sentence and its one
 * action. A use that waits for its owner's answer is no line.
 *
 * @param data - The answer.
 * @param editable - The ids of the connections the person may edit (Edit, else View).
 * @returns The lines; none for any other failure.
 */
export function refusalLines(data: Pick<AnswerBodyData, 'code' | 'missing'>, editable: ReadonlySet<string>): IRefusalLine[] {
	if (data.code !== TASK_AUTH_REQUIRED) return [];
	return connectionNodesOf(data).map((node) => {
		const title = node.title ?? node.node;
		return { node: node.node, title, label: node.label, after: connectionWithType(title, node.label).after, sentence: sentenceOf(node.text), action: actionOf(node, editable) };
	});
}

/**
 * The nodes a refusal names for a connection problem: every entry but the
 * uses that wait for their owner's answer, which the consent dialog asks.
 *
 * @param data - The answer.
 * @returns The entries, in the server's order.
 */
function connectionNodesOf(data: Pick<AnswerBodyData, 'missing'>): MissingEntry[] {
	return (data.missing ?? []).filter((node) => !isConsentReason(node.reason));
}

// =============================================================================
// CONSENT
// =============================================================================

/** The one button of a refusal whose uses wait for their owner's answer. */
export const REVIEW_AND_ALLOW = 'Review and allow…';

/**
 * The button a refused request offers when only its uses' answers are
 * missing: it opens the consent dialog on the question the answer stores.
 *
 * @param data - The answer.
 * @returns The label and the question, or null when the refusal is any other.
 */
export function consentActionOf(data: Pick<AnswerBodyData, 'code' | 'missing' | 'consent'>): { label: string; question: ConsentQuestion } | null {
	if (refusalDialogOf(data) !== 'consent' || !data.consent) return null;
	return { label: REVIEW_AND_ALLOW, question: data.consent };
}

/**
 * The sentence of a refusal whose uses wait for their owner's answer.
 *
 * @param question - The question.
 * @param agentName - The agent's name.
 * @returns `<agent> cannot answer until N connections are allowed for it.`
 */
function consentSentence(question: ConsentQuestion, agentName: string): string {
	const waiting = question.uses.filter((use) => !use.granted).length;
	return `${agentName} cannot answer until ${waiting === 1 ? '1 connection is' : `${waiting} connections are`} allowed for it.`;
}

// =============================================================================
// OPENING
// =============================================================================

/** What opening an agent asks of the person next: a connection screen, or the consent dialog. */
export type OpeningNeed = { kind: 'connection'; request: ConnectionPaneRequest } | { kind: 'consent'; question: ConsentQuestion };

/**
 * What the opening asks next, from the refusal its run's start gave, in the
 * server's order: the first node's connection the person can add or fix
 * here, then the consent question. Nothing when the run started, or when no
 * fix is open to the person here (the first question reports it).
 *
 * @param failure - The refusal at the start, or null when the run started.
 * @param editable - The ids of the connections the person may edit (Edit, else View).
 * @returns The need, or null.
 */
export function openingNeed(failure: Pick<AnswerBodyData, 'code' | 'missing' | 'consent'> | null, editable: ReadonlySet<string>): OpeningNeed | null {
	if (!failure) return null;
	const fix = refusalLines(failure, editable).find((line) => line.action !== null);
	if (fix) return { kind: 'connection', request: fix.action!.request };
	const consent = consentActionOf(failure);
	return consent ? { kind: 'consent', question: consent.question } : null;
}

/** What the conversation sends again once the consent dialog allowed a refused request. */
export type ConsentResend = { kind: 'text'; text: string } | { kind: 'files'; uploadId: number };

/**
 * What to send again after the consent dialog closed on a refused answer:
 * the question typed just before the answer, or the files of the upload
 * bubble before it. Nothing after Cancel or "Ask an admin". What the
 * opening asked (a connection, then the dialog) is for no answer (`answerId`
 * null): once it has what it asked for, the request sent again is the one
 * whose answer is the newest, when the run's start refused it for its
 * connections (a question sent while the opening asked).
 *
 * @param allowed - True when the dialog ran (it allowed everything asked).
 * @param rows - The conversation's rows.
 * @param answerId - The refused answer's row id, or null for what the opening asked.
 * @returns The request to send again, or null.
 */
export function resendAfterConsent(allowed: boolean, rows: readonly ChatMessage[], answerId: number | null): ConsentResend | null {
	// Step 1: Cancel sends nothing
	if (!allowed) return null;

	// Step 2: the answer: the one named, or the newest when the run's start refused it for its connections
	let answered = answerId;
	if (answered === null) {
		const newest = [...rows].reverse().find((row) => row.sender === 'bot' && row.body?.kind === BODY_ANSWER);
		if (!newest || (newest.body!.data as AnswerBodyData).code !== TASK_AUTH_REQUIRED) return null;
		answered = newest.id;
	}

	// Step 3: the caller's row just before the answer is what it answered
	const at = rows.findIndex((row) => row.id === answered);
	const asked = at > 0 ? rows.slice(0, at).reverse().find((row) => row.sender === 'user') : undefined;
	if (!asked) return null;
	if (!asked.body) return { kind: 'text', text: asked.text };
	return asked.body.kind === BODY_UPLOAD ? { kind: 'files', uploadId: asked.id } : null;
}

/**
 * What to send again once the connection screen a refused answer's line
 * opened has saved (a connection added, fixed or turned on): the request
 * that answer was for, as after the consent dialog. Nothing when the screen
 * was opened from anywhere else, or when a newer answer followed it (the
 * person asked again meanwhile, and that ask stands).
 *
 * @param rows - The conversation's rows.
 * @param answerId - The refused answer's row id whose line opened the screen, or null.
 * @returns The request to send again, or null.
 */
export function resendAfterPaneSave(rows: readonly ChatMessage[], answerId: number | null): ConsentResend | null {
	if (answerId === null) return null;
	const newest = [...rows].reverse().find((row) => row.sender === 'bot' && row.body?.kind === BODY_ANSWER);
	if (newest?.id !== answerId) return null;
	return resendAfterConsent(true, rows, answerId);
}
