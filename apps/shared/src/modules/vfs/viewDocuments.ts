// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** What the editor documents over a workspace view share: state kept per view, and the version an Overwrite adopts. */

import type { IWorkspaceFileSystem } from './vfsTypes';

/** One Map per workspace view, made on first use; it goes with the view. */
export function perView<T>(): (view: IWorkspaceFileSystem) => Map<string, T> {
	const maps = new WeakMap<IWorkspaceFileSystem, Map<string, T>>();
	return (view) => {
		let map = maps.get(view);
		if (!map) maps.set(view, (map = new Map()));
		return map;
	};
}

/**
 * The version an Overwrite adopts: the one a read past the cache returns, which counts the server's copy it
 * takes in, and that copy as the freshness baseline. The view reads the copy again, so a read that a change
 * overtook is not adopted, and a change that lands during the read moves the file past it, so the save asks
 * again. A file not on the server yet keeps the view's version.
 */
export async function adoptStoredVersion(view: IWorkspaceFileSystem, path: string): Promise<number> {
	const version = view.version(path);
	view.invalidate(path);
	try {
		return (await view.readVersioned(path, { stored: true })).version;
	} catch {
		return version;
	}
}
