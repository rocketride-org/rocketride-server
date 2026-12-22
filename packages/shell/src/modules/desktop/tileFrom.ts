// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TILE FROM: who put a tile on the Desktop, and whether its Remove sticks
// =============================================================================
//
// A tile in a stored layout carries marks (`by`): `me` for the person's own
// add, `team:<id>` for a team, `org` for the workspace. The tile menu names
// the teams and the workspace (never a person), and a tile a team or the
// workspace put there offers Remove once the layout says `push`. Pure: no
// React, no fetch.

// =============================================================================
// RULES
// =============================================================================

/**
 * Whether Remove sticks on a tile a team or the workspace put on the
 * Desktop: the layout is stored (`rev` above 0; a layout built in memory has
 * rev 0 and the server never writes to it), it says `push`, and the tile
 * carries a `team:` or `org` mark. Own adds, personal pins and local dev
 * registrations (mark `me` only) keep the default rule.
 *
 * @param layout - The person's layout, if any.
 * @param by - The tile's marks (`[]` when it is in no group).
 * @returns True when the server takes the tile out of the layout on Remove.
 */
export function removeSticks(layout: { push?: unknown; rev?: number } | null | undefined, by: readonly string[]): boolean {
	return layout?.push === true && (layout.rev ?? 0) > 0 && by.some((mark) => mark === 'org' || mark.startsWith('team:'));
}

/**
 * The teams that put a tile on the Desktop (known teams only, in mark order),
 * then the workspace. Never a person.
 *
 * @param by - The tile's marks.
 * @param teamName - The name of a team by id, or undefined for one the person does not know.
 * @param workspaceName - The workspace's name, for the `org` mark.
 * @returns The names, none when only the person put it there.
 */
export function fromNames(by: readonly string[], teamName: (id: string) => string | undefined, workspaceName: string): string[] {
	const names: string[] = [];
	for (const mark of by) {
		if (!mark.startsWith('team:')) continue;
		const name = teamName(mark.slice('team:'.length));
		if (name && !names.includes(name)) names.push(name);
	}
	if (by.includes('org') && workspaceName && !names.includes(workspaceName)) names.push(workspaceName);
	return names;
}

/**
 * Names as a sentence lists them: "A", "A and B", "A, B and C".
 *
 * @param names - At least one name.
 * @returns The list.
 */
export function listNames(names: readonly string[]): string {
	return names.length < 2 ? (names[0] ?? '') : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

/**
 * The tile menu's "From" line.
 *
 * @param by - The tile's marks.
 * @param teamName - The name of a team by id, or undefined for one the person does not know.
 * @param workspaceName - The workspace's name, for the `org` mark.
 * @returns "From A", "From A and B", "From A, B and C", or null when no team or workspace put it there.
 */
export function fromLine(by: readonly string[], teamName: (id: string) => string | undefined, workspaceName: string): string | null {
	const names = fromNames(by, teamName, workspaceName);
	return names.length === 0 ? null : `From ${listNames(names)}`;
}

/**
 * The toast after a Remove: "<app> removed." or, when a team or the
 * workspace put it there, "<app> removed. <A> still has it." ("<A> and <B>
 * still have it.").
 *
 * @param app - The app's name.
 * @param names - Who put it there ({@link fromNames}).
 * @returns The toast's words.
 */
export function removedLine(app: string, names: readonly string[]): string {
	if (names.length === 0) return `${app} removed.`;
	return `${app} removed. ${listNames(names)} ${names.length > 1 ? 'still have it.' : 'still has it.'}`;
}
