// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Folders: the tree the paths of a store's documents make. A store keeps one
 * path per document and no folders, so the folders come from the parts of the
 * paths, and only a path that a document has can be asked for.
 */

/** One entry of the tree. */
export interface Folder {
	/** The part of the path from the root down to it, which no other entry shares. */
	key: string;
	/** What it adds to the entry above it. */
	name: string;
	/** Whether documents are stored under exactly this path. */
	stored: boolean;
	/** What is in it: folders first, then by name. */
	children: Folder[];
}

/** An entry while the tree is built. */
interface Branch {
	key: string;
	stored: boolean;
	children: Map<string, Branch>;
}

/** The entries of one level, in order. A folder that only leads to one entry is drawn as one with it. */
function level(branches: Map<string, Branch>, above: string): Folder[] {
	return [...branches.values()]
		.map((branch) => {
			let shown = branch;
			while (!shown.stored && shown.children.size === 1) [shown] = shown.children.values();
			const added = shown.key.slice(above.length);
			return { key: shown.key, name: above ? added.replace(/^\//, '') : added, stored: shown.stored, children: level(shown.children, shown.key) };
		})
		.sort((a, b) => Number(b.children.length > 0) - Number(a.children.length > 0) || a.name.localeCompare(b.name, undefined, { numeric: true }));
}

/**
 * The tree of some paths, divided at their slashes.
 *
 * @param paths - The paths documents are stored under.
 * @returns The entries of the first level.
 */
export function foldersOf(paths: string[]): Folder[] {
	const root = new Map<string, Branch>();
	for (const path of paths) {
		let at: Branch | undefined;
		let key = '';
		// A slash belongs to the part after it, and one at the end to the last part, so the parts make up the path again.
		for (const part of path.match(/\/*[^/]+(?:\/+$)?/g) ?? [path]) {
			key += part;
			const siblings: Map<string, Branch> = at ? at.children : root;
			at = siblings.get(key) ?? { key, stored: false, children: new Map() };
			siblings.set(key, at);
		}
		if (at) at.stored = true;
	}
	return level(root, '');
}
