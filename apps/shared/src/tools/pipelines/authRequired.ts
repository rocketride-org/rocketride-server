// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What a run refused with `TASK_AUTH_REQUIRED` is, and what a host with no
 * dialog says about it.
 *
 * A Play of a pipeline whose nodes cannot run on the connection they name is
 * refused by the server with the code `TASK_AUTH_REQUIRED`, every such node
 * listed in `missing` (`{ node, type, label, name?, reason, level?,
 * credentialId?, scopes?, text, title? }`). The refusal may be the SDK's exception or
 * the same fields as plain data (it crossed a bridge). A host with a dialog
 * shows "Connections required" (`components/AuthRequiredDialog`, its lines
 * from `requiredLines.ts`). A host with no dialog (VS Code's toast, the
 * sidebar's Run) shows {@link authRequiredText} with {@link OPEN_PIPELINE}.
 *
 * The same refusal may name uses that wait for their connection owner's
 * answer (`consent_needed`, `admin_consent_needed`) and carry the question
 * (`consent`). {@link refusalDialogOf} decides, for every host, whether a
 * refusal gets "Connections required" or the shell's consent dialog.
 *
 * This module imports nothing from the shell, directly or through another
 * module: the VS Code extension host loads it, and may not load the shell.
 *
 * Pure, so the rules are tested under node:test without a server.
 */

import type { ConsentQuestion, ConsentUse, CredentialBindingReason, MissingCredential } from 'rocketride';

// =============================================================================
// CONSTANTS
// =============================================================================

/** One node a refusal names, with the node's title when the server gives one. */
export type MissingEntry = MissingCredential & { title?: string };

/** The server's code for a run refused because nodes cannot run on the connection they name. */
export const TASK_AUTH_REQUIRED = 'TASK_AUTH_REQUIRED';

/** The action of a host with no dialog: open the pipeline, whose editor shows the dialog. */
export const OPEN_PIPELINE = 'Open pipeline';

// =============================================================================
// RULES
// =============================================================================

/**
 * Whether an error is a run the server refused because nodes cannot run on
 * the connection they name. The CODE decides, never the message.
 *
 * @param err - What the failed call threw, or the refusal as plain data.
 * @returns True for a `TASK_AUTH_REQUIRED` refusal.
 */
export function isAuthRequiredRefusal(err: unknown): boolean {
	// Step 1: only an object can carry the server's code
	if (typeof err !== 'object' || err === null) return false;

	// Step 2: the code the SDK copies from the server's reply decides
	return (err as { code?: unknown }).code === TASK_AUTH_REQUIRED;
}

/** Which dialog a refused run gets: "Connections required", or the consent dialog. */
export type RefusalDialog = 'connections' | 'consent';

/** The reasons that ask a connection's owner for an answer, where every other reason asks for a fix. */
const CONSENT_REASONS: ReadonlySet<string> = new Set(['consent_needed', 'admin_consent_needed']);

/**
 * Whether a reason asks for a connection owner's answer rather than a fix.
 *
 * @param reason - A refusal entry's reason.
 * @returns True for `consent_needed` and `admin_consent_needed`.
 */
export function isConsentReason(reason: string): boolean {
	return CONSENT_REASONS.has(reason);
}

/**
 * The fields of a server object that hold a value: a null is a field the
 * server left empty, the same as one it did not send.
 *
 * @param raw - The object.
 * @returns A copy without its null fields.
 */
function filledFields(raw: object): Record<string, unknown> {
	return Object.fromEntries(Object.entries(raw).filter(([, value]) => value !== null && value !== undefined));
}

/**
 * The question a refusal carries beside its consent entries: what the
 * consent dialog asks. Read from the SDK's field, else the server's packet
 * the SDK keeps, else the same field as plain data (it crossed a bridge).
 * The subject and each use are kept whole, as the server sent them (an
 * earlier grant's settings, `grantedSettings`, and a request that waits,
 * `requested`, among them), with the fields an answer sends back checked.
 * A use without those fields is left out.
 *
 * @param err - What the failed call threw, or the refusal as plain data.
 * @returns The question, or null when the refusal carries none (or none that is well formed).
 */
export function consentQuestionOf(err: unknown): ConsentQuestion | null {
	// Step 1: only an object carries the question
	if (typeof err !== 'object' || err === null) return null;
	const carrier = err as { consent?: unknown; dapResult?: { consent?: unknown } };
	const raw = carrier.consent ?? carrier.dapResult?.consent;
	if (typeof raw !== 'object' || raw === null) return null;

	// Step 2: the subject, whole, or no question
	const { subject, uses } = raw as { subject?: unknown; uses?: unknown };
	if (typeof subject !== 'object' || subject === null || !Array.isArray(uses)) return null;
	const { kind, publisherOrgId, publisher, name, version } = subject as Record<string, unknown>;
	if ((kind !== 'pipeline' && kind !== 'app') || typeof publisherOrgId !== 'string' || typeof publisher !== 'string' || typeof name !== 'string') return null;

	// Step 3: each use, whole, when it has what an answer sends back
	const kept: ConsentUse[] = [];
	for (const entry of uses) {
		if (typeof entry !== 'object' || entry === null) continue;
		const { node, type, name: useName, level, connectionId, settings, platformNode, answerable, granted, ...rest } = filledFields(entry);
		if (typeof node !== 'string' || typeof type !== 'string' || typeof useName !== 'string' || typeof connectionId !== 'string' || !connectionId) continue;
		if ((level !== 'user' && level !== 'team' && level !== 'org') || typeof answerable !== 'boolean' || typeof granted !== 'boolean') continue;
		kept.push({
			...rest,
			node,
			type,
			name: useName,
			level,
			connectionId,
			settings: typeof settings === 'object' && settings !== null && !Array.isArray(settings) ? { ...(settings as Record<string, unknown>) } : {},
			platformNode: platformNode !== false,
			answerable,
			granted,
		});
	}
	return { subject: { ...filledFields(subject), kind, publisherOrgId, publisher, name, version: typeof version === 'number' ? version : null }, uses: kept };
}

/**
 * Which dialog a refused run gets. Every host asks this one function. A
 * refusal that names a connection problem (no name, not found, disabled,
 * not allowed) gets "Connections required", whatever else it names: those
 * are fixed first, and the start that follows asks for consent if it still
 * needs it. Only a refusal whose entries are all consent reasons, and that
 * carries the question with a use not yet allowed, gets the consent dialog.
 * Consent entries with no question (the refusal of another person's run)
 * cannot be answered here: "Connections required" shows the server's words.
 *
 * @param err - What the failed call threw, or the refusal as plain data.
 * @returns The dialog, or null when the failure is not a `TASK_AUTH_REQUIRED` refusal.
 */
export function refusalDialogOf(err: unknown): RefusalDialog | null {
	// Step 1: any other failure is the host's usual error
	if (!isAuthRequiredRefusal(err)) return null;

	// Step 2: a connection problem is fixed first
	if (missingNodesOf(err).some((entry) => !isConsentReason(entry.reason))) return 'connections';

	// Step 3: consent alone remains, and the question says what to answer
	const question = consentQuestionOf(err);
	return question && question.uses.some((use) => !use.granted) ? 'consent' : 'connections';
}

/**
 * The nodes a `TASK_AUTH_REQUIRED` refusal names.
 *
 * @param err - What the failed call threw, or the refusal as plain data.
 * @returns The well-formed entries, in the server's order; none when the error lists none.
 */
export function missingNodesOf(err: unknown): MissingEntry[] {
	// Step 1: only an object can carry the list
	if (typeof err !== 'object' || err === null) return [];

	// Step 2: the SDK's field first, else the server's packet the SDK keeps
	const carrier = err as { missing?: unknown; dapResult?: { missing?: unknown } };
	const typed = entriesIn(carrier.missing);
	return typed.length > 0 ? typed : entriesIn(carrier.dapResult?.missing);
}

/**
 * The well-formed entries of a value that should be a refusal's list: each
 * with a string node, type, label, reason and text, kept whole as the server
 * sent it (an app's pipeline file, `pipe`, among its fields), its title,
 * level, connection and scopes kept when they have their type.
 *
 * @param value - The list (any value).
 * @returns The entries, in order.
 */
function entriesIn(value: unknown): MissingEntry[] {
	if (!Array.isArray(value)) return [];
	const entries: MissingEntry[] = [];
	for (const raw of value) {
		if (typeof raw !== 'object' || raw === null) continue;
		const { node, type, label, reason, level, credentialId, scopes, text, title, ...rest } = filledFields(raw);
		if (typeof node !== 'string' || !node || typeof type !== 'string' || typeof label !== 'string' || typeof reason !== 'string' || typeof text !== 'string') continue;
		const entry: MissingEntry = { ...rest, node, type, label, reason: reason as CredentialBindingReason, text };
		if (typeof title === 'string' && title.trim()) entry.title = title.trim();
		if (level === 'user' || level === 'team' || level === 'org') entry.level = level;
		if (typeof credentialId === 'string' && credentialId) entry.credentialId = credentialId;
		if (Array.isArray(scopes)) entry.scopes = scopes.flatMap((scope) => (typeof scope === 'object' && scope !== null && typeof (scope as { field?: unknown }).field === 'string' ? [{ field: (scope as { field: string }).field, value: (scope as { value?: unknown }).value ?? null }] : []));
		entries.push(entry);
	}
	return entries;
}

/**
 * The server's own words on a refusal: the exception's message, or the
 * `message` of the refusal as plain data.
 *
 * @param err - The refusal.
 * @returns The words, or ''.
 */
export function refusalMessageOf(err: unknown): string {
	if (typeof err !== 'object' || err === null) return '';
	const message = (err as { message?: unknown }).message;
	return typeof message === 'string' ? message.trim() : '';
}

/**
 * A sentence of the server's words as a line of its own: a capital first
 * letter and a full stop.
 *
 * @param text - The words.
 * @returns The sentence.
 */
export function sentenceOf(text: string): string {
	const trimmed = text.trim();
	if (!trimmed) return '';
	const capital = trimmed.charAt(0).toUpperCase() + trimmed.slice(1);
	return /[.!?]$/.test(capital) ? capital : `${capital}.`;
}

/**
 * The pipeline as people read its name: quoted, or "This pipeline".
 *
 * @param pipelineName - The pipeline's name ('' when unknown).
 * @returns The words.
 */
function pipelineWords(pipelineName: string): string {
	const name = pipelineName.trim();
	return name ? `"${name}"` : 'This pipeline';
}

/**
 * The dialog's title.
 *
 * @param pipelineName - The pipeline's name ('' when unknown).
 * @returns `"<name>" cannot start`.
 */
export function authRequiredTitle(pipelineName: string): string {
	return `${pipelineWords(pipelineName)} cannot start`;
}

/**
 * The words a host with no dialog shows for a refused run, beside
 * {@link OPEN_PIPELINE}.
 *
 * @param err - What the failed run threw, or the refusal as plain data.
 * @param pipelineName - The pipeline's name ('' when unknown).
 * @returns `"<name>" cannot start: N nodes have no connection they may use.`;
 *   with no connection problem, `"<name>" cannot start until N connections
 *   are allowed for it.` when uses wait for their owner's answer; or null
 *   when the refusal is not about connections.
 */
export function authRequiredText(err: unknown, pipelineName: string): string | null {
	// Step 1: any other refusal is the host's usual error
	if (!isAuthRequiredRefusal(err)) return null;

	// Step 2: how many nodes have a connection problem; with none, how many uses wait for their owner's answer
	const entries = missingNodesOf(err);
	const count = entries.filter((entry) => !isConsentReason(entry.reason)).length;
	const title = authRequiredTitle(pipelineName);
	const asked = entries.length - count;
	if (count === 0 && asked > 0) return `${title} until ${asked === 1 ? '1 connection is' : `${asked} connections are`} allowed for it.`;

	// Step 3: the server's own words when it named none
	if (count === 0) {
		const message = refusalMessageOf(err);
		return message ? `${title}: ${sentenceOf(message)}` : `${title}.`;
	}
	return count === 1 ? `${title}: 1 node has no connection it may use.` : `${title}: ${count} nodes have no connection they may use.`;
}
