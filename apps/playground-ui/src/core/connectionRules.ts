// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * When a connection's row is written, where a connection moves once its
 * agent is read, and when the row it moved from may be removed. Shared by
 * the browser app and the dev tool, so both keep one connection per source
 * and both date a connection by its last open (the browser lands on the
 * newest). Pure functions over plain data (the one store read is passed
 * in), so node:test drives them directly.
 */

import type { AgentSessionGroup, ConnectionNode } from './history';
import type { AgentSource } from './model';
import { connectionKey } from './sources';
import type { ConnectionLabel } from './useConnections';

// =============================================================================
// THE ROW
// =============================================================================

/**
 * Whether reading an agent writes its connection's row. An open always does:
 * the row's date is when the agent was used last, which the browser's
 * landing and the tree's order read. A read that is not an open (a re-read
 * after the connection came back, a tab the host restored) writes it only
 * when it is missing or the agent's name, icon or way in changed.
 *
 * @param group - The connection's row as the tree holds it, if it has one.
 * @param label - What the read says about the agent.
 * @param opened - Whether this read is the user's open of it.
 * @returns True when the row is to be written.
 */
export function rowWanted(group: Pick<AgentSessionGroup, 'title' | 'icon' | 'subtitle'> | undefined, label: ConnectionLabel, opened: boolean): boolean {
	// step: an open records the use, even when nothing about the agent changed
	if (opened) return true;
	// step: any other read only repairs a missing row or a changed label
	return !group || group.title !== label.name || group.icon !== label.icon || group.subtitle !== label.way;
}

// =============================================================================
// THE KEY
// =============================================================================

/**
 * Where a connection moves once its agent is read: to its source's address
 * ({@link connectionKey}) when it was opened under another one (a pipe's),
 * its pane shows a New conversation and this is the pane's first read, so
 * nothing has been sent under the old key yet.
 *
 * @param source - The source the read picked.
 * @param openedWith - The address the connection is open under.
 * @param sessionId - The conversation the pane shows (null = a New conversation).
 * @param first - Whether this is the pane's first successful read.
 * @returns The address to move to, or null when the connection stays.
 */
export function movedKey(source: AgentSource | null, openedWith: string, sessionId: string | null, first: boolean): string | null {
	// step: a re-read, or an older conversation kept under the old key, stays where it is
	if (!first || sessionId !== null) return null;
	// step: a connection already under its source's address, or an agent with no source, stays too
	const key = connectionKey(source, openedWith);
	return key !== openedWith ? key : null;
}

// =============================================================================
// THE PLACEHOLDER
// =============================================================================

/**
 * Whether a move may remove the row under the address a connection moved
 * from (the placeholder an open that could not read its pipe wrote there).
 * Removing a connection deletes every conversation stored under it, so the
 * row goes only when a tree that has been read holds it with nothing under
 * it. Before a read has set the tree, the empty tree says nothing about the
 * store; a row the tree does not hold is one the move cannot see. Either
 * way the row stays: an empty row left behind costs a line in the tree, a
 * wrong removal costs the conversations.
 *
 * @param tree - The connections as last read.
 * @param loaded - Whether a read has set the tree.
 * @param id - The address the connection moved from.
 * @returns True when the row is to be removed.
 */
export function placeholderRemovable(tree: ReadonlyArray<Pick<ConnectionNode, 'group' | 'conversations'>>, loaded: boolean, id: string): boolean {
	// step: an unread tree says nothing about what the row holds, so nothing is removed on it
	if (!loaded) return false;
	// step: a row the tree does not hold is not known to be empty, so it is left alone
	const node = tree.find((n) => n.group.id === id);
	if (!node) return false;
	// step: only a row the tree shows with no conversation under it goes
	return node.conversations.length === 0;
}

/**
 * Whether the placeholder is removed, decided in two gates. The first is
 * {@link placeholderRemovable} over the tree, synchronous: a tree that says
 * anything but "read, and empty" ends it, and the store is never asked. The
 * tree holds only the newest conversations, though, so an empty row there
 * may still have older ones stored; the second gate asks the store about
 * its whole catalog. The row goes only when that read succeeds and says
 * the connection holds none: a failed or refused read, or any answer but
 * "none", keeps it.
 *
 * @param tree - The connections as last read.
 * @param loaded - Whether a read has set the tree.
 * @param id - The address the connection moved from.
 * @param storeHolds - Asks the store whether any conversation is kept under an address.
 * @returns True when the row is to be removed.
 */
export async function placeholderConfirmed(tree: ReadonlyArray<Pick<ConnectionNode, 'group' | 'conversations'>>, loaded: boolean, id: string, storeHolds: (id: string) => Promise<boolean>): Promise<boolean> {
	// step: the tree's gate first: an unread tree, a row it does not hold, or a row with
	// conversations keeps the row without asking the store
	if (!placeholderRemovable(tree, loaded, id)) return false;
	try {
		// step: the store's own answer over its whole catalog; only a plain "none" removes
		return (await storeHolds(id)) === false;
	} catch {
		// step: a failed or refused read is no answer, and nothing is deleted on no answer
		return false;
	}
}
