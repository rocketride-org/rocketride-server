// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The words the node config panel's door Test shows for the scope word it
 * tested: "Tested as you (@team → your home team's database)".
 *
 * Kept out of NodeConfigPanel so the wording is testable without a canvas.
 */

// =============================================================================
// Scope words
// =============================================================================

/**
 * A team name as the server's scope grammar takes it after the `@`: it does
 * not start with `@`, `=`, `/` or a backslash, holds no `/` or backslash, and
 * is not one of the root words the doors refuse (`@spec`, `@public`, the
 * retired `@user`). The same rule as the database nodes' scope pattern
 * (rocketride_sql's IValidator.SCOPE_PATTERN).
 */
const TEAM_NAME = /^(?!(?:spec|public|user)$)[^@=/\\][^/\\]*$/i;

/**
 * Which database a scope word reaches for the person testing it.
 *
 * The Test runs as the signed-in person, as their own Play does: a deployment
 * called by someone else may reach another database, so the result says whose.
 * Only `@me`, `@team`, `@org`, an empty word and `@<team name>` are scope
 * words. Anything else (no leading `@`, an identity such as `=team/...`, a
 * path, `@spec`) reaches no database: the server refuses it, the result rows
 * say why, and the line names it as the scope it is rather than a team.
 *
 * The word is read as the server reads it: trailing spaces fall away (it
 * trims a name after the `@`), a leading space does not (a word that does
 * not start with `@` or `=` is refused), and a word of spaces alone is no
 * empty word.
 *
 * @param word - The scope word, as the Test sent it.
 * @returns The words for the "tested as you" line.
 */
export function probeTarget(word: string): string {
	const scope = word.trimEnd();
	const lower = scope.toLowerCase();
	if (!word || lower === '@me') return 'your own database';
	if (lower === '@team') return "your home team's database";
	if (lower === '@org') return "your organization's database";
	if (scope.startsWith('@') && TEAM_NAME.test(scope.slice(1))) return `the ${scope.slice(1)} team's database`;
	return `the scope ${JSON.stringify(word)}`;
}

/** What the panel knows when it draws the Test button. */
export interface IProbeButtonState {
	/** A client is connected (null while disconnected). */
	connected: boolean;
	/** A Test is already running. */
	probing: boolean;
	/** The form is being saved. */
	submitting: boolean;
	/** The node's full definition is still loading: its defaults (the graph's name) are not known yet. */
	definitionPending: boolean;
}

/**
 * Whether the Test button is disabled.
 *
 * A Test sends the form's values with the definition's defaults for an unset
 * field, so it waits for the full definition: run before it loads, it would
 * leave out a default such as the graph's name and test less than a run reads.
 *
 * @param state - What the panel knows when it draws the button.
 * @returns True when the Test cannot run now.
 */
export function probeDisabled(state: IProbeButtonState): boolean {
	return !state.connected || state.probing || state.submitting || state.definitionPending;
}
