// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// SIDEBAR FOOTER MENU — the platform footer items, shared across frames
// =============================================================================
//
// Extracted from Sidebar so the classic column and the workbench frames
// (vscode/cursor modes) assemble the SAME footer menu — Home, Settings, Tour,
// Theme, Switch App, Log out — instead of each frame
// growing its own copy that drifts. The items are platform chrome, not app
// content: whatever frame hosts the SidebarFooter, the menu is this one.
// =============================================================================

import React, { useCallback, useMemo } from 'react';
import { Compass, LayoutGrid, LogOut, Palette, Plug, Settings } from 'lucide-react';
import {
	BxBookOpen, BxCog, BxPalette, BxExport, BxGridAlt, BxHome, BxPointer, BxUser,
} from '../BoxIcon';
import { ConnectionManager } from '../../connection/connection';
import { useAuthUser } from '../../hooks/useAuthUser';
import { tabSession } from '../../util/devGate';
import { getHomeAppId } from '../../constants';
import { useWorkspace } from '../workspace/WorkspaceContext';
import { useTourMenu } from '../workspace/firstUse';
import type { ShellAccountConfig } from '../workspace/types';
import type { SidebarFooterMenuItem } from '../sidebar-footer/SidebarFooter';
import { useSubscriptions } from '../../hooks/useSubscriptions';
import { CONNECTIONS_LANDING_SECTION } from 'rocketride';
import { useWaitingConsentCountWhen } from '../../modules/connection-consent/store';
import { waitingConsentLine } from '../../modules/connection-consent/words';

// =============================================================================
// APP ICON
// =============================================================================

/**
 * App-switcher icon: renders the app's logo when available, otherwise a
 * two-letter monogram fallback (initials of the first two words, or the
 * first two characters of a single-word name).
 *
 * Defined at module scope so it keeps a stable component identity across
 * renders instead of being recreated inline per menu item.
 */
export const AppIcon: React.FC<{ name: string; iconUrl?: string; size?: number }> = ({ name, iconUrl, size = 16 }) => {
	if (iconUrl) {
		return (
			<img
				src={iconUrl}
				alt=""
				width={size}
				height={size}
				style={{ borderRadius: 4, objectFit: 'cover', flexShrink: 0, display: 'block' }}
			/>
		);
	}

	const words = name.trim().split(/\s+/).filter(Boolean);
	const monogram = (words.length > 1 ? words.slice(0, 2).map((w) => w[0]).join('') : name.slice(0, 2)).toUpperCase();

	return (
		<span
			style={{
				width: size,
				height: size,
				flexShrink: 0,
				borderRadius: 4,
				display: 'flex',
				alignItems: 'center',
				justifyContent: 'center',
				background: 'var(--rr-bg-surface-alt)',
				color: 'var(--rr-text-secondary)',
				fontSize: Math.round(size * 0.5),
				fontWeight: 700,
				lineHeight: 1,
			}}
		>
			{monogram}
		</span>
	);
};

// =============================================================================
// TYPES
// =============================================================================

/** Inputs for {@link useSidebarFooterMenu} — the frame's own configuration. */
export interface ISidebarFooterMenuOptions {
	/** Account info and logout callback. */
	account: ShellAccountConfig;
	/** When true, the app switcher submenu is hidden. */
	hideAppSwitcher?: boolean;
	/** Callback to open a shell overlay (account, settings). */
	onOverlay: (overlay: 'account' | 'settings') => void;
	/** Server-probed edition flag — gates SaaS-only items (Account overlay). */
	isSaas?: boolean;
	/** The app asked for the plan at its sidebar's foot: Home and Tour take the
	 *  words and icons the Desktop and the Catalog use for them. */
	desktopWords?: boolean;
	/** Opens the documentation, for a frame whose foot has no Documentation row: the menu lists it instead. */
	onOpenDocs?: () => void;
}

/** What the hook hands back to the hosting frame. */
export interface ISidebarFooterMenu {
	/** The assembled footer menu items, ready for SidebarFooter. */
	footerMenuItems: SidebarFooterMenuItem[];
	/** The deployment's home app id ($HOME resolution for header buttons). */
	homeAppId: string;
}

// =============================================================================
// HOOK
// =============================================================================

/**
 * Assembles the platform footer menu for a sidebar frame.
 *
 * Reads the workspace (theme options, app manifest, active app) and the
 * subscription gate itself; the frame only supplies its own configuration.
 *
 * @param options - See {@link ISidebarFooterMenuOptions}.
 * @returns The menu items and the resolved home app id.
 */
export function useSidebarFooterMenu({ account, hideAppSwitcher, onOverlay, isSaas, desktopWords, onOpenDocs }: ISidebarFooterMenuOptions): ISidebarFooterMenu {
	const { prefs, setTheme, themeOptions, activeAppId, appManifest } = useWorkspace();
	const { isOnDesktop } = useSubscriptions();
	const authUser = useAuthUser();
	// The app on screen has a guided tour: the menu offers it again.
	const tour = useTourMenu();
	// Consent requests waiting for the signed-in admin's answer; only a hosted server keeps consents
	const waiting = useWaitingConsentCountWhen(!!isSaas && !!authUser);

	/** Apply a theme — delegates to the context's setTheme which handles both prefs and CSS. */
	const handleThemeSelect = useCallback((themeId: string) => {
		setTheme(themeId);
	}, [setTheme]);

	const showAppSwitcher = !hideAppSwitcher && appManifest.length > 1;

	// "Home" destination depends on deployment mode: SaaS lands on
	// rocketride.home, OSS on rocketride.hello (must match Shell's defaultAppId).
	const homeAppId = getHomeAppId(!!isSaas);

	const footerMenuItems: SidebarFooterMenuItem[] = useMemo(() => {
		// A DEEP-APP tab (session-locked: hideAppSwitcher) is the app's own
		// surface — Home is the same exit from it as Switch App, so both
		// leave the menu together. Settings/Theme stay: they configure the
		// experience the user is in, not a way out of it.
		const items: SidebarFooterMenuItem[] = [
			...(hideAppSwitcher ? [] : [{ id: 'home', label: desktopWords ? 'Desktop' : 'Home', icon: desktopWords ? LayoutGrid : BxHome, onClick: () => ConnectionManager.getInstance().emit('shell:switchApp', { appId: homeAppId }) } as SidebarFooterMenuItem]),
			// Settings is a global workspace view (shell "General" plus any installed app's
			// settings), so it's always available. Per-app gating lives in SettingsProvider.
			// Account is a Settings SECTION (no footer entry of its own since
			// 2026-10-26; the legacy 'account' overlay id deep-links into the
			// Settings overlay).
			// Consent requests waiting for this admin are counted here and on the account row;
			// with any waiting, Settings opens on Agent Connections, where they are listed.
			waiting > 0
				? { id: 'settings', label: 'Settings', icon: BxCog, dividerBefore: !hideAppSwitcher, count: waiting, statusText: waitingConsentLine(waiting), onClick: () => ConnectionManager.getInstance().emit('shell:openOverlay', { id: 'settings', section: CONNECTIONS_LANDING_SECTION }) }
				: { id: 'settings', label: 'Settings', icon: BxCog, dividerBefore: !hideAppSwitcher, onClick: () => onOverlay('settings') },
			// Every app that has a guided tour gets this entry, with no code of its own (useAppTour).
			...(tour.available ? [{ id: 'tour', label: 'Tour', icon: desktopWords ? Compass : BxPointer, onClick: tour.replay } as SidebarFooterMenuItem] : []),
			...(onOpenDocs ? [{ id: 'docs', label: 'Documentation', icon: BxBookOpen, onClick: onOpenDocs } as SidebarFooterMenuItem] : []),
			{
				id: 'theme', label: 'Theme', icon: BxPalette, dividerBefore: true,
				submenu: themeOptions.map((t) => ({
					id: t.id, label: t.name, checked: prefs.theme === t.id,
					onClick: () => handleThemeSelect(t.id),
				})),
			},
		];

		if (showAppSwitcher) {
			/**
			 * Handles app switching with subscription gating.
			 * If the target app is paid and the user is not subscribed,
			 * navigates to home and triggers the subscribe flow.
			 */
			const handleSwitchApp = (appId: string) => {
				console.log('[SidebarFooterMenu] handleSwitchApp called with appId:', appId);
				ConnectionManager.getInstance().emit('shell:switchApp', { appId });
			};

			// A DEV tab's locked app is a first-class destination for the
			// tab's life: it registers locally (never on the server desktop),
			// so without this carve-out the switcher offers no way BACK to
			// the app under development after visiting Home or another app.
			const devAppId = tabSession().dev ? tabSession().appId : '';
			items.push({
				id: 'apps', label: 'Switch App', icon: BxGridAlt,
				submenu: appManifest
					.filter((a) => a.id !== 'rocketride.home' && a.id !== 'rocketride.hello')
					.filter((a) => isOnDesktop(a.id) || a.id === devAppId)
					.sort((a, b) => a.name.localeCompare(b.name))
					.map((app) => ({
						id: app.id, label: app.id === devAppId ? `${app.name} (dev)` : app.name, checked: activeAppId === app.id,
						icon: ({ size }: { size?: number }) => <AppIcon name={app.name} iconUrl={app.icon} size={size} />,
						onClick: () => handleSwitchApp(app.id),
					})),
			});
		}

		// The session entry follows the identity: an anonymous session can
		// only log IN, a signed-in one can only log OUT — never both, never
		// the wrong one.
		if (authUser) {
			items.push({ id: 'logout', label: 'Log out', icon: BxExport, dividerBefore: true, onClick: () => account.onLogout?.() });
		} else {
			// The ACTIVE app rides the request: sign-in must land the user
			// back where they started it (the pending-app id survives the
			// OAuth round trip and outranks the tab's startup lock).
			items.push({ id: 'login', label: 'Log in', icon: BxUser, dividerBefore: true, onClick: () => ConnectionManager.getInstance().emit('shell:loginRequest', activeAppId ? { appId: activeAppId } : {}) });
		}

		if (!desktopWords) return items;

		// Where the menu sits beside the Desktop (the plan foot), it reads as the Desktop's own
		// account menu does: the two ways out first, then Settings, Connections, Tour and Appearance
		// in that order and under those icons, then the Theme submenu and Sign out. Any other
		// row keeps the place it has in the plain menu.
		const openSection = (section: string) => ConnectionManager.getInstance().emit('shell:openOverlay', { id: 'settings', section });
		const find = (id: string) => items.find((item) => item.id === id);
		const exits = [find('home'), find('apps')].filter((item): item is SidebarFooterMenuItem => !!item);
		const settings = find('settings');
		const tourItem = find('tour');
		const docs = find('docs');
		const theme = find('theme');
		const session = find('logout') ?? find('login');
		const mirrored = [
			...exits,
			...(settings ? [{ ...settings, icon: Settings, dividerBefore: exits.length > 0 }] : []),
			{ id: 'connections', label: 'Connections', icon: Plug, onClick: () => openSection(CONNECTIONS_LANDING_SECTION) },
			...(tourItem ? [tourItem] : []),
			...(docs ? [docs] : []),
			{ id: 'appearance', label: 'Appearance', icon: Palette, onClick: () => openSection('account:appearance') },
			...(theme ? [{ ...theme, dividerBefore: false }] : []),
			...(session ? [session.id === 'logout' ? { ...session, label: 'Sign out', icon: LogOut } : session] : []),
		] as SidebarFooterMenuItem[];
		return mirrored;
	}, [themeOptions, prefs.theme, showAppSwitcher, hideAppSwitcher, appManifest, activeAppId, isOnDesktop, account, authUser, handleThemeSelect, onOverlay, isSaas, homeAppId, tour.available, tour.replay, waiting, desktopWords, onOpenDocs]);

	return { footerMenuItems, homeAppId };
}
