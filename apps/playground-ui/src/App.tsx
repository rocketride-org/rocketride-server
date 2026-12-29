// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The browser app: the sidebar's search and recent agents list, the open
 * conversation (or the picker) on the right. Opened by an agent tile or a
 * link (`?pipe=<address>`), Simple by default. Opened on its own, it lands
 * on the agent used last, in a New conversation; the picker is the page
 * only when there is no recent agent yet (W4). This one mount owns the
 * history catalog.
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { ShellAppProps } from 'shell';
import { AppLayout, useShellConnection } from 'shell';
import { pipeLinkFromLocation, writePipeLinkToLocation } from 'shared/components/pipe-picker';
import { AgentPicker } from './components/AgentPicker';
import { RecentAgents } from './components/RecentAgents';
import { ConversationPane } from './components/ConversationPane';
import { movedKey, rowWanted } from './core/recentAgentRules';
import type { AgentSessionMeta } from './core/history';
import type { AgentInfo } from './core/model';
import { useSelection, useViewChoice } from './core/selection';
import { wayName } from './core/sources';
import { useRecentAgents } from './core/useRecentAgents';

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
	const recent = useRecentAgents(isConnected);
	const { simple, toggle } = useViewChoice('simple');
	const [link] = useState(() => pipeLinkFromLocation()?.pipe ?? null);
	const { selection, open, startNew, openRow } = useSelection(link);
	const [activeSession, setActiveSession] = useState<string | null>(null);
	const [expanded, setExpanded] = useState<Record<string, boolean>>({});
	const [onItsOwn, setOnItsOwn] = useState<ReadonlySet<string>>(new Set());
	// Whether the landing has been decided (once, when the tree is first read).
	const landed = useRef(link !== null);

	// ── Landing ───────────────────────────────────────────────────────────
	// step: opened on its own, the app goes to the agent used last (the tree's
	// first row), in a New conversation; with no recent agent, the picker stays
	useEffect(() => {
		if (landed.current || recent.loading) return;
		landed.current = true;
		const newest = recent.tree[0]?.group.id;
		if (newest && selection.agentId === null) startNew(newest);
	}, [recent.loading, recent.tree, selection.agentId, startNew]);

	// The open agent is the page's link, so a reload or a shared URL comes back to it.
	useEffect(() => {
		if (selection.agentId) writePipeLinkToLocation(selection.agentId);
	}, [selection.agentId]);

	// ── Moves ─────────────────────────────────────────────────────────────

	const openConversation = useCallback(
		(agentId: string, sessionId: string) => {
			if (agentId === selection.agentId && sessionId === activeSession) return;
			setActiveSession(sessionId);
			open(agentId, sessionId);
		},
		[activeSession, open, selection.agentId]
	);

	// An agent's row: its newest conversation in a new pane; the agent shown is opened again, so its opening asks again
	const openRecent = useCallback(
		(agentId: string) => {
			const node = recent.tree.find((n) => n.group.id === agentId);
			const newest = node?.conversations[0]?.sessionId ?? null;
			setActiveSession(newest);
			openRow(agentId, newest);
		},
		[recent.tree, openRow]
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
		if (!selection.agentId) return;
		setActiveSession(null);
		startNew(selection.agentId);
	}, [selection.agentId, startNew]);

	// ── Writes ────────────────────────────────────────────────────────────

	const handleSaved = useCallback(
		(meta: AgentSessionMeta, current: boolean) => {
			// A pane that closed before its request settled still commits its row, but never moves the selection.
			if (current) setActiveSession(meta.sessionId);
			void recent.commit(meta);
		},
		[recent]
	);

	/**
	 * The open pane read its agent: moves a pipe's agent to its source's,
	 * marks whether it works on its own, and writes the agent's row.
	 *
	 * @param agent - What the pane read.
	 * @param first - Whether this is the pane's first read (its open).
	 */
	const handleAgentRead = useCallback(
		(agent: AgentInfo, first: boolean) => {
			const id = selection.agentId;
			if (!id) return;
			// step: an agent is kept under its source's address, so a pipe opened from the
			// picker or a tile lands on the same agent as that source's canvas button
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
			// step: an agent opened from a tile or a link becomes an agent, named as listed.
			// Every pane is mounted by an open (a click, a link, the landing), so its first read
			// writes the row and dates the agent as used last, which the landing reads;
			// a re-read after the connection came back writes it only when the label changed
			const label = { name: agent.listing.name, icon: agent.listing.icon, way: wayName(agent.sources, agent.source) };
			const node = recent.tree.find((n) => n.group.id === id);
			if (rowWanted(node?.group, label, first)) void recent.openAgent(id, label);
		},
		[recent, selection.agentId, selection.sessionId, startNew]
	);

	// ── View ──────────────────────────────────────────────────────────────

	const sidebar = (
		<RecentAgents
			tree={recent.tree}
			selected={{ agentId: selection.agentId, sessionId: activeSession }}
			onItsOwn={onItsOwn}
			expanded={expanded}
			error={recent.error}
			simple={simple}
			listsWhenEmpty={false}
			onToggle={(id) => setExpanded((cur) => ({ ...cur, [id]: !cur[id] }))}
			onOpenAddress={openAddress}
			onOpenAgent={openRecent}
			onOpenConversation={openConversation}
			onRemoveAgent={(id, sessionIds) => {
				if (id === selection.agentId) open(null, null);
				void recent.removeAgent(id, sessionIds);
			}}
			onDeleteConversation={(sessionId) => {
				if (sessionId === activeSession && selection.agentId) newConversation();
				void recent.deleteConversation(sessionId);
			}}
		/>
	);

	return (
		<AppLayout sidebar={sidebar} showStatus>
			{selection.agentId ? <ConversationPane key={`${selection.agentId}|${selection.sessionId ?? 'new'}|${selection.fresh}`} agentId={selection.agentId} sessionId={selection.sessionId} simple={simple} onToggleView={toggle} onSaved={handleSaved} onNewConversation={newConversation} onChooseAnother={() => open(null, null)} onUseSource={openAddress} onAgentRead={handleAgentRead} /> : <AgentPicker simple={simple} writeLink onChoose={openAddress} />}
		</AppLayout>
	);
};

export default App;
