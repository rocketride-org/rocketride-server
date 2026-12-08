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
 * The spaces the server trims from the name after the `@`, as a class body:
 * every character Python's str.strip() removes. JavaScript's trim() removes
 * another set (it takes U+FEFF and leaves U+001C to U+001F and U+0085).
 */
const NAME_SPACE = '\\t-\\r\\u001c-\\u0020\\u0085\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000';

/** NAME_SPACE at either end of the name (built from a string: a control-range regex literal trips no-control-regex). */
const NAME_SPACES = new RegExp(`^[${NAME_SPACE}]+|[${NAME_SPACE}]+$`, 'g');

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
 * The word is read as the server reads it: the name after the `@` is
 * trimmed, so `@ org` is `@org` and `@ Development` the team Development,
 * while a space before the `@` stays (a word that does not start with `@` or
 * `=` is refused), and a word of spaces alone is no empty word.
 *
 * @param word - The scope word, as the Test sent it.
 * @returns The words for the "tested as you" line.
 */
export function probeTarget(word: string): string {
	if (!word) return 'your own database';
	const name = word.startsWith('@') ? word.slice(1).replace(NAME_SPACES, '') : '';
	const root = name.toLowerCase();
	if (root === 'me') return 'your own database';
	if (root === 'team') return "your home team's database";
	if (root === 'org') return "your organization's database";
	if (name && TEAM_NAME.test(name)) return `the ${name} team's database`;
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
