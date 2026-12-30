// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The menu at the top of Builder's one-column sidebar: which list shows under it. It stays on screen while the
 * sidebar is closed: the icons keep their size and height and only the labels go.
 */

import React, { useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import type { ViewMenuEntry } from 'shell';
import { BxPlus, ConnectionManager, SidebarMenu, useSidebarCollapsed } from 'shell';
import { getAgentStatus, subscribeAgentStatus, type AgentMascotState } from 'shared/modules/agent/agentStatus';
import { AppsIcon } from 'shared/components/icons/AppsIcon';
import { CodiconTypeHierarchy } from 'shared/components/icons/Codicon';
import { LiveAgentMascot } from 'shared/tools/agent/LiveAgentMascot';
import { BUILTIN_TOOL_IDS } from 'shared/tools/builtinIds';
import { useStageExpanded } from '../mode/builderStage';
import { STAGE_IN, STAGE_IN_CSS } from '../mode/stageMotion';

/** Keeps an icon at its own width in the open row's narrower icon slot, so it is no smaller there than when closed. */
const FULL_SIZE: CSSProperties = { flexShrink: 0 };

/** The icons are the ones Coder's rail draws for the same modules. */
const SECTIONS: ViewMenuEntry[] = [
	{ id: BUILTIN_TOOL_IDS.agent, label: 'Chats', icon: <LiveAgentMascot size={20} zoom={1.35} /> },
	{ id: BUILTIN_TOOL_IDS.apps, label: 'Apps', icon: <AppsIcon size={20} style={FULL_SIZE} /> },
	{ id: BUILTIN_TOOL_IDS.pipelines, label: 'Pipelines', icon: <CodiconTypeHierarchy size={20} style={FULL_SIZE} /> },
];

/** The closed rail's last row; open, the chats list under the menu has this row itself. */
const NEW_CHAT: ViewMenuEntry = { id: 'new-session', label: 'New chat', icon: <BxPlus size={20} /> };

/** What the browser tab says while it is behind another one. */
const TAB_TITLES: Partial<Record<AgentMascotState, string>> = { thinking: 'Working…', 'needs-you': 'Needs your answer', done: 'Done' };

/** The selected row in the neutral ground, in place of the theme's list highlight. */
const NAV_STYLE = { flexShrink: 0, '--rr-bg-list-active': 'var(--rr-bg-surface-alt)', '--rr-fg-list-active': 'var(--rr-text-primary)' } as CSSProperties;

/**
 * The open menu, drawn here so its rows match the closed rail: the same 20px icons at the same heights (38px
 * apart), with the label beside them. SidebarMenu's own open rows are shorter and shrink the icons.
 */
const OPEN_STYLE: CSSProperties = { padding: '4px 6px 2px' };
const openRow = (active: boolean, hovered: boolean): CSSProperties => ({
	display: 'flex',
	alignItems: 'center',
	gap: 10,
	width: '100%',
	height: 36,
	marginBottom: 2,
	// the icon's centre sits where the closed rail puts it
	padding: '0 8px 0 11.5px',
	border: 'none',
	borderRadius: 6,
	cursor: 'pointer',
	font: 'inherit',
	fontSize: 14,
	textAlign: 'left',
	background: active ? 'var(--rr-bg-list-active)' : hovered ? 'var(--rr-bg-list-hover)' : 'transparent',
	color: active ? 'var(--rr-fg-list-active)' : 'var(--rr-text-primary)',
});

const OpenRow: React.FC<{ entry: ViewMenuEntry; active: boolean; onPress: () => void }> = ({ entry, active, onPress }) => {
	const [hovered, setHovered] = useState(false);
	return (
		<button type="button" aria-current={active || undefined} style={openRow(active, hovered)} onClick={onPress} onMouseEnter={() => setHovered(true)} onMouseLeave={() => setHovered(false)}>
			{entry.icon}
			<span className={STAGE_IN}>{entry.label}</span>
		</button>
	);
};

export type StageSection = 'agent' | 'apps' | 'pipelines';

/** The sections in order, as the sidebar's tab order. */
export const STAGE_TAB_ORDER: string[] = SECTIONS.map((section) => section.id);

/** `onSelect` shows a section's list; a closed sidebar opens for it. */
export const StageNav: React.FC<{ section: StageSection; onSelect: (section: StageSection) => void; onNewSession: () => void }> = ({ section, onSelect, onNewSession }) => {
	const collapsed = useSidebarCollapsed();
	// step: an expanded app closes an open sidebar to its icons. The shell remembers what an app asks for, so
	// it is asked to open again when the app shrinks, the mode changes or the page goes.
	const expanded = useStageExpanded();
	useEffect(() => {
		if (!expanded || collapsed) return;
		const collapse = (next: boolean): void => ConnectionManager.getInstance().emit('shell:setSidebarCollapsed', { collapsed: next });
		const reopen = (): void => collapse(false);
		collapse(true);
		window.addEventListener('pagehide', reopen);
		return () => {
			window.removeEventListener('pagehide', reopen);
			reopen();
		};
		// eslint-disable-next-line react-hooks/exhaustive-deps -- only on expanding and shrinking: the person may open the sidebar meanwhile
	}, [expanded]);
	// step: behind another tab, this one's title says what the agent does; the page's own title comes back with the tab
	useEffect(() => {
		let own: string | null = null;
		let finished = false;
		const restore = (): void => {
			if (own !== null) document.title = own;
			own = null;
			finished = false;
		};
		const show = (): void => {
			if (!document.hidden) return restore();
			const state = getAgentStatus();
			// 'done' lasts a moment: it stays in the title until the tab is seen or the agent goes on
			if (state === 'done') finished = true;
			else if (state === 'thinking' || state === 'needs-you' || state === 'stuck') finished = false;
			const title = TAB_TITLES[finished ? 'done' : state];
			if (!title) return restore();
			own ??= document.title;
			document.title = title;
		};
		const unsubscribe = subscribeAgentStatus(show);
		document.addEventListener('visibilitychange', show);
		return () => {
			unsubscribe();
			document.removeEventListener('visibilitychange', show);
			restore();
		};
	}, []);
	return (
		<nav aria-label="Builder" data-rr-tour="builder-menu" style={NAV_STYLE}>
			<style>{STAGE_IN_CSS}</style>
			{collapsed ? (
				<SidebarMenu menu={{ entries: [...SECTIONS, NEW_CHAT] }} activeId={section} onSelect={(id) => (id === NEW_CHAT.id ? onNewSession() : onSelect(id as StageSection))} />
			) : (
				<div style={OPEN_STYLE}>
					{SECTIONS.map((entry) => (
						<OpenRow key={entry.id} entry={entry} active={entry.id === section} onPress={() => onSelect(entry.id as StageSection)} />
					))}
				</div>
			)}
		</nav>
	);
};
