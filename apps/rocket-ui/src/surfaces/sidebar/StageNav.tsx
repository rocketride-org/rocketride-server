// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The menu at the top of Builder's one-column sidebar: which list shows under it. It stays on screen while the
 * sidebar is closed, as Coder's rail does: the icons keep their place and only the labels go.
 */

import React, { useEffect } from 'react';
import type { ViewMenuEntry } from 'shell';
import { BxPlus, ConnectionManager, SidebarMenu, useSidebarCollapsed } from 'shell';
import { AppsIcon } from 'shared/components/icons/AppsIcon';
import { CodiconTypeHierarchy } from 'shared/components/icons/Codicon';
import { LiveAgentMascot } from 'shared/tools/agent/LiveAgentMascot';
import { BUILTIN_TOOL_IDS } from 'shared/tools/builtinIds';
import { useStageExpanded } from '../mode/builderStage';

/** The icons are the ones Coder's rail draws for the same modules. */
const SECTIONS: ViewMenuEntry[] = [
	{ id: BUILTIN_TOOL_IDS.agent, label: 'Sessions', icon: <LiveAgentMascot size={20} zoom={1.35} /> },
	{ id: BUILTIN_TOOL_IDS.apps, label: 'Your apps', icon: <AppsIcon size={20} /> },
	{ id: BUILTIN_TOOL_IDS.pipelines, label: 'Pipelines', icon: <CodiconTypeHierarchy size={20} /> },
];

const NEW_SESSION: ViewMenuEntry = { id: 'new-session', label: 'New session', icon: <BxPlus size={20} /> };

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
	return (
		<nav aria-label="Builder" data-rr-tour="builder-menu" style={{ flexShrink: 0 }}>
			{/* Open, the Sessions list has its own New session row */}
			<SidebarMenu menu={{ entries: collapsed ? [...SECTIONS, NEW_SESSION] : SECTIONS }} activeId={section} onSelect={(id) => (id === NEW_SESSION.id ? onNewSession() : onSelect(id as StageSection))} />
		</nav>
	);
};
