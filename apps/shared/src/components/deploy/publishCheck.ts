// MIT License
//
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
// PUBLISH CHECK — what the people a version is published for will meet (pure)
// =============================================================================

/**
 * Before a version is published to an audience, the server answers what the
 * version uses and which of those connections nobody at the audience's
 * levels provides, with the reason (`deploy.uses`). This module turns that
 * answer into the Publish dialog's words: one line per connection, a warning
 * that counts the missing ones, and the Publish button's label. The check
 * warns; it never blocks.
 */

import type { ConnectionUse, PublicationUses, UnavailableReason, UnavailableUse } from 'rocketride';
import { connectionWithType } from 'shell';
import type { ConnectionPaneRequest, IAgentConnectionsContext } from 'shell';

// =============================================================================
// TYPES
// =============================================================================

/** The check, as the dialog holds it. */
export type PublishCheck =
	/** Asked, not yet answered. */
	| { state: 'checking' }
	/** The person may not publish there: the server's sentence. */
	| { state: 'refused'; text: string }
	/** The version records nothing about what it uses. */
	| { state: 'not_recorded' }
	/** What it uses; `unavailable` null when the server could not read the audience's connections. */
	| { state: 'answered'; uses: ConnectionUse[]; unavailable: UnavailableUse[] | null };

/** The level an audience's connections are read at. */
export type AudienceLevel = { kind: 'user' } | { kind: 'team'; teamId: string } | { kind: 'org' };

/** An audience, as the dialog's sentences name it. */
export interface IAudience {
	/** What the publish takes ('@me', a team, '=org/<oid>', '@public'). */
	target: string;
	/** Its name in a sentence ('Development', 'you', 'the workspace'). */
	name: string;
	/** Its name as an owner ("Development's", 'your', "the workspace's"). */
	possessive: string;
	/** Whose connections the server reads for it. */
	level: AudienceLevel;
}

/** One line of the check: one connection the version uses. */
export interface IPublishCheckLine {
	/** Stable key: the type and name, or the node for a node that names none. */
	key: string;
	/** The connection's name; the node's title or id when it names none. */
	name: string;
	/** The type's label. */
	label: string;
	/** The words after the name: ` · <label>`, or ` connection` when the name is the label (the shell's `connectionWithType`). */
	after: string;
	/** Who provides it for the audience, or why nobody does. */
	sentence: string;
	/** True: provided; false: not; null: not checked. */
	ok: boolean | null;
	/** The first use the line stands for: the node "Choose another…" opens. */
	use: ConnectionUse;
	/** Why it is not provided, when it is not. */
	reason?: UnavailableReason;
	/** Offers "Choose another…": nobody provides the name, or the node names none. */
	chooseAnother: boolean;
	/** Offers "Provide <name> for <audience>…": the person is an admin of the audience's level and nobody provides the name. */
	provide: boolean;
}

// =============================================================================
// THE ANSWER
// =============================================================================

/**
 * The check for the server's answer.
 *
 * @param answer - What `deploy.uses` answered.
 * @returns Not recorded when it answers neither `uses` nor `unavailable`; else the uses and what is unavailable.
 */
export function publishCheckOf(answer: PublicationUses): PublishCheck {
	if (!answer.uses && !answer.unavailable) return { state: 'not_recorded' };
	return { state: 'answered', uses: answer.uses ?? answer.unavailable ?? [], unavailable: answer.unavailable ?? null };
}

/**
 * The check for a refused call: the person may not publish there.
 *
 * @param error - What the call threw.
 * @returns The refusal, in the server's words.
 */
export function refusedCheck(error: unknown): PublishCheck {
	return { state: 'refused', text: error instanceof Error ? error.message : String(error) };
}

// =============================================================================
// THE AUDIENCE
// =============================================================================

/**
 * An audience as the sentences name it. The person's own space is "you";
 * the organization and the store are read at the workspace's level, so they
 * are named "the workspace"; a team by its label.
 *
 * @param target - What the publish takes.
 * @param label - The audience's label in the dialog.
 * @returns The audience.
 */
export function audienceOf(target: string, label: string): IAudience {
	if (target === '@me') return { target, name: 'you', possessive: 'your', level: { kind: 'user' } };
	if (target === '@public' || target === '@org' || target.startsWith('=org/')) return { target, name: 'the workspace', possessive: "the workspace's", level: { kind: 'org' } };
	const teamId = target.startsWith('=team/') ? target.slice('=team/'.length) : target;
	return { target, name: label, possessive: `${label}'s`, level: { kind: 'team', teamId } };
}

/**
 * Whether the person is an admin of the audience's level: they may provide a
 * connection there. Everyone provides for themselves.
 *
 * @param audience - The audience.
 * @param context - Who the person is to the connection screens; null while unknown.
 * @returns True when they may.
 */
export function canProvideFor(audience: IAudience, context: IAgentConnectionsContext | null): boolean {
	if (!context) return false;
	const level = audience.level;
	if (level.kind === 'user') return true;
	if (level.kind === 'org') return context.workspaceAdmin;
	return context.workspaceAdmin || context.teamsAdministered.some((team) => team.id === level.teamId);
}

// =============================================================================
// THE WORDS
// =============================================================================

/**
 * A sentence with its first letter in capitals.
 *
 * @param text - The sentence.
 * @returns It, capitalized.
 */
function capitalized(text: string): string {
	return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * Why nobody at the audience's levels provides a use, in the dialog's words.
 *
 * @param use - The unavailable use.
 * @param audience - The audience.
 * @returns One sentence.
 */
export function reasonSentence(use: UnavailableUse, audience: IAudience): string {
	switch (use.reason) {
		case 'name_not_found':
			return `Nobody provides this for ${audience.name}. People without their own will be asked for one, and scheduled runs will not start.`;
		case 'connection_disabled':
			return capitalized(`${audience.possessive} ${use.name ?? ''} is disabled.`);
		case 'sign_in_needed':
			return capitalized(`${audience.possessive} ${use.name ?? ''} needs signing in again.`);
		case 'no_connection_name':
			return `The node ${use.node} has no connection yet: open it and pick one, or add one.`;
		case 'admin_consent_needed':
			return capitalized(`${audience.possessive} ${use.name ?? ''} needs an admin's approval for this agent: scheduled runs will not start until then.`);
	}
}

/**
 * The line of a use the audience has.
 *
 * @param audience - The audience.
 * @returns One sentence.
 */
function providedSentence(audience: IAudience): string {
	return `Provided for ${audience.name}.`;
}

/**
 * The line of a use the server could not check: it could not read the audience's connections.
 *
 * @param audience - The audience.
 * @returns One sentence.
 */
function uncheckedSentence(audience: IAudience): string {
	return capitalized(`${audience.possessive} connections could not be read.`);
}

/**
 * The key a use's line is kept under: its type and name (names ignore case,
 * as the keyring compares them), or its node when it names none.
 *
 * @param use - The use.
 * @returns The key.
 */
function lineKey(use: ConnectionUse): string {
	if (use.name === null) return `node\u0000${use.pipe ?? ''}\u0000${use.node}`;
	return `name\u0000${use.type}\u0000${use.name.trim().replace(/ +/g, ' ').toLowerCase()}`;
}

/**
 * The check's lines: one per connection the version uses (two nodes on one
 * connection are one line), in the order the version uses them.
 *
 * @param check - The check.
 * @param audience - The audience.
 * @param canProvide - The person is an admin of the audience's level.
 * @returns The lines; none until the server answers what the version uses.
 */
export function publishCheckLines(check: PublishCheck, audience: IAudience, canProvide: boolean): IPublishCheckLine[] {
	if (check.state !== 'answered') return [];

	// Step 1: the first reason the server gives for each line
	const reasons = new Map<string, UnavailableUse>();
	for (const use of check.unavailable ?? []) if (!reasons.has(lineKey(use))) reasons.set(lineKey(use), use);

	// Step 2: one line per connection, worded by its reason
	const lines = new Map<string, IPublishCheckLine>();
	for (const use of check.uses) {
		const key = lineKey(use);
		if (lines.has(key)) continue;
		const lacking = reasons.get(key);
		const reason = lacking?.reason;
		const ok = check.unavailable === null ? null : !lacking;
		const sentence = lacking ? reasonSentence(lacking, audience) : ok === null ? uncheckedSentence(audience) : providedSentence(audience);
		const shown = connectionWithType(use.name ?? (use.title || use.node), use.label);
		lines.set(key, {
			key,
			name: shown.name,
			label: use.label,
			after: shown.after,
			sentence,
			ok,
			use,
			...(reason ? { reason } : {}),
			chooseAnother: reason === 'name_not_found' || reason === 'no_connection_name',
			provide: canProvide && reason === 'name_not_found',
		});
	}
	return [...lines.values()];
}

/**
 * The warning under the lines: how many connections the audience lacks.
 *
 * @param check - The check.
 * @param audience - The audience.
 * @returns The sentence, or null when nothing is missing or nothing is known.
 */
export function publishCheckWarning(check: PublishCheck, audience: IAudience): string | null {
	const missing = publishCheckLines(check, audience, false).filter((line) => line.ok === false).length;
	if (missing === 0) return null;
	return `${missing} connection${missing === 1 ? ' is' : 's are'} not available to ${audience.name}.`;
}

/**
 * The note the check shows in place of lines.
 *
 * @param check - The check.
 * @returns The sentence, or null when the lines say it all (or the refusal does).
 */
export function publishCheckNote(check: PublishCheck): string | null {
	if (check.state === 'checking') return 'Checking the connections this version uses…';
	if (check.state === 'not_recorded') return 'What this version uses was not recorded.';
	if (check.state === 'answered' && check.uses.length === 0) return 'This version uses no connections.';
	return null;
}

/**
 * The Publish button: the main button unless a connection is missing, then
 * "<verb> anyway". It is always available; the check never blocks.
 *
 * @param check - The check.
 * @param base - The verb ('Publish', 'Rollback').
 * @returns Its label and whether it is the main button.
 */
export function publishAction(check: PublishCheck, base = 'Publish'): { label: string; primary: boolean } {
	const missing = check.state === 'answered' && (check.unavailable ?? []).length > 0;
	return missing ? { label: `${base} anyway`, primary: false } : { label: base, primary: true };
}

/**
 * The label of a line's "Provide" action.
 *
 * @param line - The line.
 * @param audience - The audience.
 * @returns "Add <name>…" for the person's own level, else "Provide <name> for <audience>…".
 */
export function provideLabel(line: IPublishCheckLine, audience: IAudience): string {
	return audience.level.kind === 'user' ? `Add ${line.name}…` : `Provide ${line.name} for ${audience.name}…`;
}

/**
 * The connection screen a line's "Provide" opens: an add of the line's type
 * and name, provided for the audience's level (the screen honours it when
 * the person may create there).
 *
 * @param line - The line.
 * @param audience - The audience.
 * @returns The request.
 */
export function provideRequestOf(line: IPublishCheckLine, audience: IAudience): ConnectionPaneRequest {
	return { mode: 'add', type: line.use.type, name: line.name, level: audience.level };
}
