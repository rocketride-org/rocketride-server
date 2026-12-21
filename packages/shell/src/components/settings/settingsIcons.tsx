// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS ICONS: the nav icon of each built-in section
// =============================================================================

import React from 'react';
import { Building, Cloud, CreditCard, Inbox, KeyRound, Palette, Plug, Server, Shield, User, UserRound, Users, type LucideIcon } from 'lucide-react';

/** Icon by section id. A section that brings its own icon keeps it. */
const BY_ID: Record<string, LucideIcon> = {
	'account:profile': User,
	'account:billing': CreditCard,
	'account:keys': KeyRound,
	'account:appearance': Palette,
	'account:requests': Inbox,
	privacy: Shield,
	'workspace:workspaces': Building,
	'workspace:teams': Users,
	'workspace:people': UserRound,
	'agent-connections': Plug,
	'host:development': Server,
	'host:deployment': Cloud,
};

/**
 * The nav icon for a section: its own, else the built-in one for its id,
 * else a neutral dot.
 *
 * @param id - The section id.
 * @param own - The icon the section declared, if any.
 * @returns The icon.
 */
export function settingsNavIcon(id: string, own?: React.ReactNode): React.ReactNode {
	if (own) return own;
	const Icon = BY_ID[id];
	return Icon ? <Icon size={15} strokeWidth={2} /> : <span className="rr-set-nav-dot" />;
}
