// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The dev tool, in Rocket Builder and VS Code. Two mounts, which may live in
 * separate webviews and talk only over the tool channel:
 *   - the SIDEBAR (the controller) draws the search and the connections tree
 *     and owns the history catalog: frames send it their saved
 *     conversations' rows. It opens every connection: a pipe's address is
 *     read first, so its tab is keyed by the source the Playground picks.
 *     A pipe it could not read opens under its own address until its frame
 *     reads it, then moves to its source's;
 *   - each FRAME is one connection's tab (docKey = the source's address). A
 *     frame with no address (a single-frame host before the first open)
 *     shows the picker.
 *
 * Channel events (names and payloads):
 *   sidebar → frames  'open'   {connectionId, sessionId}   show a conversation (null = new)
 *   sidebar → frames  'pick'   {}                          show the picker (single-frame hosts)
 *   frame → sidebar   'saved'  AgentSessionMeta            commit a conversation's row
 *   frame → sidebar   'agent'  {connectionId, name, icon, onItsOwn, way, moveTo?}
 *   frame → sidebar   'chose'  {address, name}             open a connection
 *   frame → sidebar   'active' {connectionId, sessionId}   what the frame shows
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { DevToolProps } from 'shell';
import { useShellConnection } from 'shell';
import { looksLikeAddress } from 'shared/components/pipe-picker';
import { AgentPicker } from './components/AgentPicker';
import { ConnectionsTree } from './components/ConnectionsTree';
import { ConversationPane } from './components/ConversationPane';
import { loadAgent } from './core/agentInfo';
import { movedKey, placeholderConfirmed, rowWanted } from './core/connectionRules';
import { hasConversations } from './core/history';
import type { AgentSessionMeta } from './core/history';
import type { AgentInfo } from './core/model';
import { useSelection, useViewChoice } from './core/selection';
import { connectionKey, wayName } from './core/sources';
import { useConnections } from './core/useConnections';
import type { ConnectionLabel } from './core/useConnections';

// =============================================================================
// PROTOCOL
// =============================================================================

/** 'open' payload. */
interface OpenEvent {
	connectionId: string;
	sessionId: string | null;
}

/** 'agent' payload. */
interface AgentEvent {
	connectionId: string;
	name: string;
	icon?: string;
	onItsOwn: boolean;
	/** The way in, when the agent has more than one. */
	way?: string;
	/** The source's address, when the connection is open under another one (a pipe's) and belongs there. */
	moveTo?: string;
}

/** 'chose' payload. */
interface ChoseEvent {
	address: string;
	name: string;
}

/** 'active' payload. */
interface ActiveEvent {
	connectionId: string;
	sessionId: string | null;
}

/** A connection waiting to move to its source's address, as its frame read it. */
interface PendingMove {
	/** The source's address. */
	to: string;
	/** The agent's name, icon and way in. */
	label: ConnectionLabel;
}

// =============================================================================
// SIDEBAR — the controller
// =============================================================================

/**
 * The connections tree in the host's sidebar; the history catalog's writer.
 *
 * @param props - {@link DevToolProps}.
 * @returns The sidebar.
 */
export const PlaygroundDevToolSidebar: React.FC<DevToolProps> = ({ channel, documents, activeDocKey }) => {
	const { client, isConnected } = useShellConnection();
	const connections = useConnections(isConnected);
	const { simple } = useViewChoice('advanced');
	const [active, setActive] = useState<ActiveEvent | null>(null);
	// The conversation each connection's tab shows, so fronting a tab again marks its own.
	const [shownSessions, setShownSessions] = useState<Readonly<Record<string, string | null>>>({});
	const [expanded, setExpanded] = useState<Record<string, boolean>>({});
	const [onItsOwn, setOnItsOwn] = useState<ReadonlySet<string>>(new Set());
	// Connections opened under a pipe's address whose frame has read the source they belong under, by that address.
	const [moves, setMoves] = useState<Readonly<Record<string, PendingMove>>>({});
	const { tree, loaded, commit, openAgent, removeConnection } = connections;
	// The tree as of the latest render, for handlers subscribed once.
	const treeRef = useRef(tree);
	treeRef.current = tree;
	// Whether a read has set the tree, as of the latest render, for the same handlers.
	const loadedRef = useRef(loaded);
	loadedRef.current = loaded;
	// Agents a frame read before the tree was read, by connection: their rows are judged once it is.
	const [earlyReads, setEarlyReads] = useState<Readonly<Record<string, ConnectionLabel>>>({});
	// The newest move's ticket: an open whose read answers after a later move started is dropped.
	const moveSeq = useRef(0);

	/**
	 * Drops the read a frame made of a connection before the tree was known.
	 * Called wherever the sidebar itself writes that connection's row: the
	 * user's open supersedes the earlier read, whose older label must not be
	 * judged against the row the open wrote and written back over it.
	 *
	 * @param connectionId - The connection whose row is being written.
	 */
	const forgetEarlyRead = useCallback((connectionId: string) => {
		setEarlyReads((cur) => {
			// step: nothing is kept for it: the same object back, so no re-render
			if (!(connectionId in cur)) return cur;
			// step: off the waiting list, the others untouched
			const next = { ...cur };
			delete next[connectionId];
			return next;
		});
	}, []);

	// The fronted tab decides which connection is highlighted, when the host says.
	const shownConnection = activeDocKey !== undefined ? activeDocKey || null : (active?.connectionId ?? null);

	/** Records what a frame shows: the latest move, and that connection's conversation. */
	const markActive = useCallback((event: ActiveEvent) => {
		setActive(event);
		setShownSessions((cur) => ({ ...cur, [event.connectionId]: event.sessionId }));
	}, []);

	/**
	 * Opens an address in a New conversation, in its own tab. A pipe's address
	 * is read first, so the tab is keyed by the source the Playground picks
	 * (the same key the canvas button opens); a failed read opens the address
	 * as given, and its tab says why it cannot be used. A move started while
	 * the read is out (another open, a click in the tree) wins: this open is
	 * then dropped, so it never fronts its tab over the user's later choice.
	 */
	const openAddress = useCallback(
		async (address: string, name: string) => {
			// step: this open is now the newest move
			const ticket = ++moveSeq.current;
			// step: a pipe's address is read first, so its tab is keyed by the source the Playground picks
			let key = address;
			let label: ConnectionLabel = { name };
			if (client && isConnected && address.split('.').length === 2) {
				try {
					const agent = await loadAgent(client, address);
					key = connectionKey(agent.source, address);
					label = { name: agent.listing.name, icon: agent.listing.icon, way: wayName(agent.sources, agent.source) };
				} catch {
					// step: the frame reads it again and shows the failure on its page; a read
					// that succeeds there moves the connection to its source's address
				}
				// step: a later move superseded this one while its read was out
				if (ticket !== moveSeq.current) return;
			}
			// step: the row records the open (a read its frame made before the tree was known is
			// superseded by it); the tab opens (or comes to the front) on a New conversation
			forgetEarlyRead(key);
			void openAgent(key, label);
			documents?.open(key, label.name);
			channel.sendEvent('open', { connectionId: key, sessionId: null } satisfies OpenEvent);
			markActive({ connectionId: key, sessionId: null });
		},
		[channel, client, documents, forgetEarlyRead, isConnected, markActive, openAgent]
	);

	/**
	 * Moves a connection open under a pipe's address to its source's, once its
	 * frame has read it: the row under the source records the open, the
	 * pipe's row goes when the read tree shows it with no conversations and
	 * the store confirms none is kept under it (it was only the placeholder
	 * an unread open wrote) and stays otherwise, and the source's tab takes
	 * the pipe's place in front.
	 *
	 * @param from - The pipe's address the connection is open under.
	 * @param move - Where it belongs, and the agent's label.
	 */
	const moveConnection = useCallback(
		(from: string, move: PendingMove) => {
			// step: the source's row first, so the tree never lacks the connection; an earlier
			// read kept for either address is superseded by this move
			forgetEarlyRead(move.to);
			forgetEarlyRead(from);
			void openAgent(move.to, move.label);
			// step: the pipe's row goes only when a read tree shows it with nothing under it and the
			// store, asked about its whole catalog, confirms none is kept there: a removal deletes
			// every conversation the group has, so anything less certain keeps it (placeholderConfirmed)
			void placeholderConfirmed(treeRef.current, loaded, from, hasConversations).then((gone) => {
				if (gone) void removeConnection(from);
			});
			// step: the source's tab opens before the pipe's closes, so the host never fronts a
			// third one between; a single-frame host's one frame follows the 'open'
			documents?.open(move.to, move.label.name);
			documents?.close(from);
			channel.sendEvent('open', { connectionId: move.to, sessionId: null } satisfies OpenEvent);
			markActive({ connectionId: move.to, sessionId: null });
		},
		[channel, documents, forgetEarlyRead, loaded, markActive, openAgent, removeConnection]
	);

	// A connection waiting to move moves when its tab is the one in front: moved from
	// behind, its new tab would come to the front over the one the user is on. It also
	// waits for a read to set the tree, because the move decides from the tree whether
	// the pipe's row may go (a tab the host restored can read its agent first).
	useEffect(() => {
		const move = shownConnection ? moves[shownConnection] : undefined;
		// step: nothing waits on the tab in front, or the tree is not read yet (this runs again once it is)
		if (!shownConnection || !move || !loaded) return;
		// step: off the waiting list first, so the re-render the move causes never runs it twice
		setMoves((cur) => {
			const next = { ...cur };
			delete next[shownConnection];
			return next;
		});
		// step: a tab the sidebar has since sent to one of its conversations is not on a New
		// conversation any more, so the conversation stays where it is kept
		if (shownSessions[shownConnection]) return;
		moveConnection(shownConnection, move);
	}, [loaded, moveConnection, moves, shownConnection, shownSessions]);

	// The agents frames read before the tree was read are judged against it now that it is:
	// a row the tree already holds with the same label is left alone, so its date still says
	// when it was last opened; a row that is missing, or whose label changed, is written.
	useEffect(() => {
		const waiting = Object.entries(earlyReads);
		// step: nothing waits, or the tree is still unread (this runs again once it is)
		if (!loaded || waiting.length === 0) return;
		// step: off the waiting list first, so the re-render a write causes never judges them twice
		setEarlyReads({});
		// step: each read gets the rule a read made after the tree loaded gets
		for (const [connectionId, label] of waiting) {
			const node = tree.find((n) => n.group.id === connectionId);
			if (rowWanted(node?.group, label, false)) void openAgent(connectionId, label);
		}
	}, [earlyReads, loaded, openAgent, tree]);

	// ── Frames → controller ───────────────────────────────────────────────
	useEffect(() => {
		const offs = [
			channel.onEvent('saved', (payload) => {
				const meta = payload as AgentSessionMeta;
				if (meta?.sessionId) void commit(meta);
			}),
			channel.onEvent('active', (payload) => {
				const p = payload as ActiveEvent;
				if (p?.connectionId) markActive(p);
			}),
			channel.onEvent('agent', (payload) => {
				const p = payload as AgentEvent;
				if (!p?.connectionId) return;
				// step: a connection open under a pipe's address belongs under its source's: it
				// waits for its tab to be in front, then moves (its new tab reads it again)
				const label: ConnectionLabel = { name: p.name, icon: p.icon, way: p.way };
				if (p.moveTo) {
					const move: PendingMove = { to: p.moveTo, label };
					setMoves((cur) => ({ ...cur, [p.connectionId]: move }));
					return;
				}
				// step: whether the agent works on its own here (the tree marks it)
				setOnItsOwn((cur) => {
					if (cur.has(p.connectionId) === p.onItsOwn) return cur;
					const next = new Set(cur);
					if (p.onItsOwn) next.add(p.connectionId);
					else next.delete(p.connectionId);
					return next;
				});
				// step: before a read has set the tree, every connection looks missing, and writing its
				// row then would stamp it used now though nobody opened it (a tab the host restored
				// reads its agent first); the read is kept and judged once the tree is known
				if (!loadedRef.current) {
					setEarlyReads((cur) => ({ ...cur, [p.connectionId]: label }));
					return;
				}
				// step: a frame's read is not an open here (a tab the host restored reads too), so it
				// writes the row only when it is missing or the agent's name, icon or way changed
				const node = treeRef.current.find((n) => n.group.id === p.connectionId);
				if (rowWanted(node?.group, label, false)) void openAgent(p.connectionId, label);
			}),
			channel.onEvent('chose', (payload) => {
				const p = payload as ChoseEvent;
				if (p?.address) void openAddress(p.address, p.name);
			}),
		];
		return () => offs.forEach((off) => off());
	}, [channel, commit, markActive, openAddress, openAgent]);

	// ── The sidebar's moves (each in response to a click) ─────────────────

	/**
	 * Opens a connection from the tree, in its tab, on one of its conversations.
	 *
	 * @param connectionId - The connection.
	 * @param sessionId - The conversation (null = a New conversation).
	 */
	const openIn = useCallback(
		(connectionId: string, sessionId: string | null) => {
			// step: a click in the tree is the newest move: an open whose read is still out yields to it
			moveSeq.current += 1;
			// step: opening a connection records its use (the row's date is when it was used last,
			// which the browser's landing reads), with the label the tree already holds
			const group = tree.find((n) => n.group.id === connectionId)?.group;
			forgetEarlyRead(connectionId);
			if (group) void openAgent(connectionId, { name: group.title, icon: group.icon, way: group.subtitle });
			// step: its tab opens (or comes to the front) on the conversation
			documents?.open(connectionId, group?.title ?? connectionId);
			channel.sendEvent('open', { connectionId, sessionId } satisfies OpenEvent);
			markActive({ connectionId, sessionId });
		},
		[channel, documents, forgetEarlyRead, markActive, openAgent, tree]
	);

	return (
		<ConnectionsTree
			tree={tree}
			selected={{ connectionId: shownConnection, sessionId: shownConnection ? (shownSessions[shownConnection] ?? null) : null }}
			onItsOwn={onItsOwn}
			expanded={expanded}
			error={connections.error}
			simple={simple}
			listsWhenEmpty
			onToggle={(id) => setExpanded((cur) => ({ ...cur, [id]: !cur[id] }))}
			onOpenAddress={(address, name) => void openAddress(address, name)}
			onOpenConnection={(id) => openIn(id, tree.find((n) => n.group.id === id)?.conversations[0]?.sessionId ?? null)}
			onOpenConversation={(id, sessionId) => openIn(id, sessionId)}
			onRemoveConnection={(id) => {
				documents?.close(id);
				// A single-frame host has no tab to close: its one frame, if it shows this connection, goes back to the picker.
				if (!documents && active?.connectionId === id) {
					channel.sendEvent('pick', {});
					setActive(null);
				}
				void connections.removeConnection(id);
			}}
			onDeleteConversation={(sessionId) => {
				void connections.deleteConversation(sessionId);
				// step: the frame showing it starts a new conversation. With tabs (documents), that is the
				// tab whose connection shows it; a single-frame host's one frame only when it shows it now.
				const showing = documents ? Object.keys(shownSessions).find((id) => shownSessions[id] === sessionId) : active?.sessionId === sessionId ? active.connectionId : undefined;
				if (showing) {
					channel.sendEvent('open', { connectionId: showing, sessionId: null } satisfies OpenEvent);
					markActive({ connectionId: showing, sessionId: null });
				}
			}}
		/>
	);
};

// =============================================================================
// FRAME — one connection's tab, or the picker
// =============================================================================

/**
 * One tab: the connection its docKey names (or, on single-frame hosts, the
 * one the sidebar last opened), or the picker.
 *
 * @param props - {@link DevToolProps}.
 * @returns The frame.
 */
export const PlaygroundDevTool: React.FC<DevToolProps> = ({ channel, documents, docKey }) => {
	const { simple, toggle } = useViewChoice('advanced');
	// A docKey is a connection only when it is an address (a tab restored from an older layout may not be).
	const bound = docKey && looksLikeAddress(docKey) ? docKey : null;
	const { selection, open, startNew } = useSelection(bound);

	// ── Controller → this frame ───────────────────────────────────────────
	useEffect(() => {
		const offs = [
			channel.onEvent('open', (payload) => {
				const p = payload as OpenEvent;
				if (!p?.connectionId) return;
				// A tab follows only its own connection (the picker tab, bound to none,
				// follows none); a single frame, with no document key, follows every open.
				if (docKey && p.connectionId !== bound) return;
				if (p.sessionId === null) startNew(p.connectionId);
				else open(p.connectionId, p.sessionId);
			}),
			channel.onEvent('pick', () => {
				if (!documents) open(null, null);
			}),
		];
		return () => offs.forEach((off) => off());
	}, [bound, channel, docKey, documents, open, startNew]);

	// ── This frame → controller ───────────────────────────────────────────
	const handleSaved = useCallback(
		(meta: AgentSessionMeta, current: boolean) => {
			channel.sendEvent('saved', meta);
			// A pane that closed before its request settled never moves the sidebar's selection.
			if (current && selection.connectionId) channel.sendEvent('active', { connectionId: selection.connectionId, sessionId: meta.sessionId } satisfies ActiveEvent);
		},
		[channel, selection.connectionId]
	);

	/**
	 * The pane read its agent: tells the sidebar its name, icon and way in,
	 * whether it works on its own, and where the connection belongs.
	 *
	 * @param agent - What the pane read.
	 * @param first - Whether this is the pane's first read (its open).
	 */
	const handleAgentRead = useCallback(
		(agent: AgentInfo, first: boolean) => {
			if (!selection.connectionId) return;
			// step: whether the agent works on its own here (the sidebar's tree marks it)
			const onItsOwnHere = !(agent.source?.kind === 'request' && agent.source.entry === 'data');
			// step: a pipe the sidebar could not read first opened under its own address; its first
			// read here, on a New conversation, names the source it belongs under, and the sidebar moves it
			const moveTo = movedKey(agent.source, selection.connectionId, selection.sessionId, first);
			channel.sendEvent('agent', { connectionId: selection.connectionId, name: agent.listing.name, icon: agent.listing.icon, onItsOwn: onItsOwnHere, way: wayName(agent.sources, agent.source), ...(moveTo ? { moveTo } : {}) } satisfies AgentEvent);
		},
		[channel, selection.connectionId, selection.sessionId]
	);

	const choose = useCallback(
		(address: string, name: string) => {
			channel.sendEvent('chose', { address, name } satisfies ChoseEvent);
			// A single-frame host has no tabs to open: this frame becomes the connection.
			if (!documents) startNew(address);
		},
		[channel, documents, startNew]
	);

	if (!selection.connectionId) return <AgentPicker simple={simple} writeLink={false} onChoose={choose} />;
	return (
		<ConversationPane
			key={`${selection.connectionId}|${selection.sessionId ?? 'new'}|${selection.fresh}`}
			connectionId={selection.connectionId}
			sessionId={selection.sessionId}
			simple={simple}
			onToggleView={toggle}
			onSaved={handleSaved}
			onNewConversation={() => {
				startNew(selection.connectionId!);
				channel.sendEvent('active', { connectionId: selection.connectionId!, sessionId: null } satisfies ActiveEvent);
			}}
			onChooseAnother={() => open(null, null)}
			onUseSource={choose}
			onAgentRead={handleAgentRead}
		/>
	);
};
