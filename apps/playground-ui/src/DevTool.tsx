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
 *     read first, so its tab is keyed by the source the Playground picks;
 *   - each FRAME is one connection's tab (docKey = the source's address). A
 *     frame with no address (a single-frame host before the first open)
 *     shows the picker.
 *
 * Channel events (names and payloads):
 *   sidebar → frames  'open'   {connectionId, sessionId}   show a conversation (null = new)
 *   sidebar → frames  'pick'   {}                          show the picker (single-frame hosts)
 *   frame → sidebar   'saved'  AgentSessionMeta            commit a conversation's row
 *   frame → sidebar   'agent'  {connectionId, name, icon, onItsOwn, way}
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
	const { tree, commit, openAgent } = connections;
	// The tree as of the latest render, for handlers subscribed once.
	const treeRef = useRef(tree);
	treeRef.current = tree;

	/** Records what a frame shows: the latest move, and that connection's conversation. */
	const markActive = useCallback((event: ActiveEvent) => {
		setActive(event);
		setShownSessions((cur) => ({ ...cur, [event.connectionId]: event.sessionId }));
	}, []);

	/**
	 * Opens an address in a New conversation, in its own tab. A pipe's address
	 * is read first, so the tab is keyed by the source the Playground picks
	 * (the same key the canvas button opens); a failed read opens the address
	 * as given, and its tab says why it cannot be used.
	 */
	const openAddress = useCallback(
		async (address: string, name: string) => {
			let key = address;
			let label: ConnectionLabel = { name };
			if (client && isConnected && address.split('.').length === 2) {
				try {
					const agent = await loadAgent(client, address);
					key = connectionKey(agent.source, address);
					label = { name: agent.listing.name, icon: agent.listing.icon, way: wayName(agent.sources, agent.source) };
				} catch {
					// step: the frame reads it again and shows the failure on its page
				}
			}
			void openAgent(key, label);
			documents?.open(key, label.name);
			channel.sendEvent('open', { connectionId: key, sessionId: null } satisfies OpenEvent);
			markActive({ connectionId: key, sessionId: null });
		},
		[channel, client, documents, isConnected, markActive, openAgent]
	);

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
				setOnItsOwn((cur) => {
					if (cur.has(p.connectionId) === p.onItsOwn) return cur;
					const next = new Set(cur);
					if (p.onItsOwn) next.add(p.connectionId);
					else next.delete(p.connectionId);
					return next;
				});
				const node = treeRef.current.find((n) => n.group.id === p.connectionId);
				if (!node || node.group.title !== p.name || node.group.icon !== p.icon || node.group.subtitle !== p.way) void openAgent(p.connectionId, { name: p.name, icon: p.icon, way: p.way });
			}),
			channel.onEvent('chose', (payload) => {
				const p = payload as ChoseEvent;
				if (p?.address) void openAddress(p.address, p.name);
			}),
		];
		return () => offs.forEach((off) => off());
	}, [channel, commit, markActive, openAddress, openAgent]);

	// ── The sidebar's moves (each in response to a click) ─────────────────
	const openIn = useCallback(
		(connectionId: string, sessionId: string | null) => {
			const name = tree.find((n) => n.group.id === connectionId)?.group.title ?? connectionId;
			documents?.open(connectionId, name);
			channel.sendEvent('open', { connectionId, sessionId } satisfies OpenEvent);
			markActive({ connectionId, sessionId });
		},
		[channel, documents, markActive, tree]
	);

	// The fronted tab decides which connection is highlighted, when the host says.
	const shownConnection = activeDocKey !== undefined ? activeDocKey || null : (active?.connectionId ?? null);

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

	const handleAgentRead = useCallback(
		(agent: AgentInfo) => {
			if (!selection.connectionId) return;
			const onItsOwnHere = !(agent.source?.kind === 'request' && agent.source.entry === 'data');
			channel.sendEvent('agent', { connectionId: selection.connectionId, name: agent.listing.name, icon: agent.listing.icon, onItsOwn: onItsOwnHere, way: wayName(agent.sources, agent.source) } satisfies AgentEvent);
		},
		[channel, selection.connectionId]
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
