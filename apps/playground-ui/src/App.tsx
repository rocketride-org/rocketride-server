// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The browser app: the sidebar's search and connections tree, the open
 * conversation (or the picker) on the right. Opened by an agent tile or a
 * link (`?pipe=<address>`), Simple by default. Opened on its own, it lands
 * on the agent used last, in a New conversation; the picker is the page
 * only when there is no connection yet (W4). This one mount owns the
 * history catalog.
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { ShellAppProps } from 'shell';
import { AppLayout, useShellConnection } from 'shell';
import { pipeLinkFromLocation, writePipeLinkToLocation } from 'shared/components/pipe-picker';
import { AgentPicker } from './components/AgentPicker';
import { ConnectionsTree } from './components/ConnectionsTree';
import { ConversationPane } from './components/ConversationPane';
import { movedKey, rowWanted } from './core/connectionRules';
import type { AgentSessionMeta } from './core/history';
import type { AgentInfo } from 'shared/explorer/pipe/model';
import { useSelection, useViewChoice } from './core/selection';
import { wayName } from 'shared/explorer/pipe/sources';
import { useConnections } from './core/useConnections';

// =============================================================================
// APP
// =============================================================================

/**
 * Root view.
 *
 * @param _props - The shell's app props.
 * @returns The app.
 */
const App: React.FC<ShellAppProps> = () => {
	const { isConnected } = useShellConnection();
	const connections = useConnections(isConnected);
	const { simple, toggle } = useViewChoice('simple');
	const [link] = useState(() => pipeLinkFromLocation()?.pipe ?? null);
	const { selection, open, startNew } = useSelection(link);
	const [activeSession, setActiveSession] = useState<string | null>(null);
	const [expanded, setExpanded] = useState<Record<string, boolean>>({});
	const [onItsOwn, setOnItsOwn] = useState<ReadonlySet<string>>(new Set());
	// Whether the landing has been decided (once, when the tree is first read).
	const landed = useRef(link !== null);

	// ── Landing ───────────────────────────────────────────────────────────
	// step: opened on its own, the app goes to the agent used last (the tree's
	// first row), in a New conversation; with no connection, the picker stays
	useEffect(() => {
		if (landed.current || connections.loading) return;
		landed.current = true;
		const newest = connections.tree[0]?.group.id;
		if (newest && selection.connectionId === null) startNew(newest);
	}, [connections.loading, connections.tree, selection.connectionId, startNew]);

	// The open connection is the page's link, so a reload or a shared URL comes back to it.
	useEffect(() => {
		if (selection.connectionId) writePipeLinkToLocation(selection.connectionId);
	}, [selection.connectionId]);

	// ── Moves ─────────────────────────────────────────────────────────────

	const openConversation = useCallback(
		(connectionId: string, sessionId: string) => {
			if (connectionId === selection.connectionId && sessionId === activeSession) return;
			setActiveSession(sessionId);
			open(connectionId, sessionId);
		},
		[activeSession, open, selection.connectionId]
	);

	const openConnection = useCallback(
		(connectionId: string) => {
			const node = connections.tree.find((n) => n.group.id === connectionId);
			const newest = node?.conversations[0]?.sessionId ?? null;
			setActiveSession(newest);
			open(connectionId, newest);
		},
		[connections.tree, open]
	);

	// An address from the search, the picker or a way in: a New conversation with it.
	const openAddress = useCallback(
		(address: string) => {
			landed.current = true;
			setActiveSession(null);
			startNew(address);
		},
		[startNew]
	);

	const newConversation = useCallback(() => {
		if (!selection.connectionId) return;
		setActiveSession(null);
		startNew(selection.connectionId);
	}, [selection.connectionId, startNew]);

	// ── Writes ────────────────────────────────────────────────────────────

	const handleSaved = useCallback(
		(meta: AgentSessionMeta, current: boolean) => {
			// A pane that closed before its request settled still commits its row, but never moves the selection.
			if (current) setActiveSession(meta.sessionId);
			void connections.commit(meta);
		},
		[connections]
	);

	/**
	 * The open pane read its agent: moves a pipe's connection to its source's,
	 * marks whether it works on its own, and writes the connection's row.
	 *
	 * @param agent - What the pane read.
	 * @param first - Whether this is the pane's first read (its open).
	 */
	const handleAgentRead = useCallback(
		(agent: AgentInfo, first: boolean) => {
			const id = selection.connectionId;
			if (!id) return;
			// step: a connection is kept under its source's address, so a pipe opened from the
			// picker or a tile lands on the same connection as that source's canvas button
			const moved = movedKey(agent.source, id, selection.sessionId, first);
			if (moved) {
				startNew(moved);
				return;
			}
			// step: whether the agent works on its own here (the tree marks it)
			const itsOwn = !(agent.source?.kind === 'request' && agent.source.entry === 'data');
			setOnItsOwn((cur) => {
				if (cur.has(id) === itsOwn) return cur;
				const next = new Set(cur);
				if (itsOwn) next.add(id);
				else next.delete(id);
				return next;
			});
			// step: an agent opened from a tile or a link becomes a connection, named as listed.
			// Every pane is mounted by an open (a click, a link, the landing), so its first read
			// writes the row and dates the connection as used last, which the landing reads;
			// a re-read after the connection came back writes it only when the label changed
			const label = { name: agent.listing.name, icon: agent.listing.icon, way: wayName(agent.sources, agent.source) };
			const node = connections.tree.find((n) => n.group.id === id);
			if (rowWanted(node?.group, label, first)) void connections.openAgent(id, label);
		},
		[connections, selection.connectionId, selection.sessionId, startNew]
	);

	// ── View ──────────────────────────────────────────────────────────────

	const sidebar = (
		<ConnectionsTree
			tree={connections.tree}
			selected={{ connectionId: selection.connectionId, sessionId: activeSession }}
			onItsOwn={onItsOwn}
			expanded={expanded}
			error={connections.error}
			simple={simple}
			listsWhenEmpty={false}
			onToggle={(id) => setExpanded((cur) => ({ ...cur, [id]: !cur[id] }))}
			onOpenAddress={openAddress}
			onOpenConnection={openConnection}
			onOpenConversation={openConversation}
			onRemoveConnection={(id) => {
				if (id === selection.connectionId) open(null, null);
				void connections.removeConnection(id);
			}}
			onDeleteConversation={(sessionId) => {
				if (sessionId === activeSession && selection.connectionId) newConversation();
				void connections.deleteConversation(sessionId);
			}}
		/>
	);

	return (
		<AppLayout sidebar={sidebar} showStatus>
			{selection.connectionId ? <ConversationPane key={`${selection.connectionId}|${selection.sessionId ?? 'new'}|${selection.fresh}`} connectionId={selection.connectionId} sessionId={selection.sessionId} simple={simple} onToggleView={toggle} onSaved={handleSaved} onNewConversation={newConversation} onChooseAnother={() => open(null, null)} onUseSource={openAddress} onAgentRead={handleAgentRead} /> : <AgentPicker simple={simple} writeLink onChoose={openAddress} />}
		</AppLayout>
	);
};

export default App;
