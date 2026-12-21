// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TILE FROM: who put a tile on the Desktop, and whether its Remove sticks
// =============================================================================
//
// A tile in a stored layout carries marks (`by`): `me` for the person's own
// add, `team:<id>` for a team, `org` for the workspace. The hover card names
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
 * The hover card's "From" line: the teams that put the tile there (known
 * teams only, in mark order), then the workspace. Never a person's name.
 *
 * @param by - The tile's marks.
 * @param teamName - The name of a team by id, or undefined for one the person does not know.
 * @param workspaceName - The workspace's name, for the `org` mark.
 * @returns "From A", "From A and B", "From A, B and C", or null when no team or workspace put it there.
 */
export function fromLine(by: readonly string[], teamName: (id: string) => string | undefined, workspaceName: string): string | null {
	const names: string[] = [];
	for (const mark of by) {
		if (!mark.startsWith('team:')) continue;
		const name = teamName(mark.slice('team:'.length));
		if (name && !names.includes(name)) names.push(name);
	}
	if (by.includes('org') && workspaceName && !names.includes(workspaceName)) names.push(workspaceName);
	if (names.length === 0) return null;
	if (names.length === 1) return `From ${names[0]}`;
	return `From ${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}
