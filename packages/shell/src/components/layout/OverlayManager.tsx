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
// OVERLAY MANAGER — shell-owned modal dialogs (Account, Settings)
// =============================================================================

import React, { useCallback, useEffect, useState } from 'react';
import { ConnectionManager } from '../../connection/connection';
import SettingsProvider from '../../providers/SettingsProvider';
import { SettingsCloseContext } from '../settings/SettingsCloseContext';
import { useShellLook } from '../workspace/WorkspaceContext';
import { injectSettingsStyles } from '../settings/settingsStyles';
import { injectLookStyles } from '../../themes/lookStyles';
import { takeSettingsLink } from '../../util/settingsLink';
import { WORKSPACES_SECTION_ID } from '../../modules/account/WorkspaceSettings';

// =============================================================================
// TYPES
// =============================================================================

/** Shell overlay pages that render as modal dialogs over the client area.
 *  'environment' stays in the type because the frozen `shell:openOverlay`
 *  vocabulary and the Sidebar's `onOverlay` name it; stored environment
 *  variables are removed, so a request for it opens nothing. */
export type ShellOverlay = 'account' | 'settings' | 'environment' | null;

/** Opaque overlay ids a guest app is allowed to request via `shell:openOverlay`. */
const OPENABLE_OVERLAYS = ['account', 'settings'] as const;

/** Type guard: is `id` a valid openable overlay id (not null/unknown)? */
const isOpenableOverlay = (id: unknown): id is (typeof OPENABLE_OVERLAYS)[number] => typeof id === 'string' && (OPENABLE_OVERLAYS as readonly string[]).includes(id);

/** The Settings section id the legacy 'account' overlay maps to. */
const ACCOUNT_SECTION_ID = 'account:profile';

/** sessionStorage flag the Workspaces list sets before committing a
 *  switch: a freshly (re)mounted OverlayManager that finds it opens Settings
 *  at the Workspaces section — continuity for the person who initiated the
 *  switch there. sessionStorage, not state: the in-process rescope remounts
 *  this component, and the rescope's reload FALLBACK replaces the page. */
export const WORKSPACE_SWITCH_LAND_KEY = 'rr:workspace-switch-land';

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Props for the OverlayManager component.
 */
export interface OverlayManagerProps {
	/** Children (the client area content rendered behind the overlay). */
	children: React.ReactNode;
}

/**
 * Manages shell-owned overlay dialogs (Account, Settings) that render
 * as modal dialogs over the client area.
 *
 * Provides the overlay state and `onOverlay` callback to child components
 * via the exported `useOverlay` hook.
 */
export const OverlayManager: React.FC<OverlayManagerProps> = ({ children }) => {
	// --- Overlay state -------------------------------------------------------
	const [overlay, setOverlayState] = useState<ShellOverlay>(null);
	/** Settings deep link: the nav section the NEXT settings open lands on. */
	const [settingsSection, setSettingsSection] = useState<string | undefined>(undefined);

	/** Overlay setter: 'account' opens Settings at its section (its own modal
	 *  is gone); 'environment' opens nothing. */
	const setOverlay = useCallback((id: ShellOverlay) => {
		if (id === 'environment') return;
		if (id === 'account') {
			setOverlayState('settings');
			setSettingsSection(ACCOUNT_SECTION_ID);
		} else {
			// Clear any stale deep link; the openOverlay listener re-sets it
			// right after when the request carries a section.
			setSettingsSection(undefined);
			setOverlayState(id);
		}
	}, []);

	/** Closes the currently open overlay. */
	const closeOverlay = useCallback(() => {
		setOverlayState(null);
		setSettingsSection(undefined);
	}, []);

	// --- Post-switch landing ---------------------------------------------------
	// A workspace switch initiated from Settings > Workspaces remounts this
	// component (in-process rescope) or reloads the page (fallback); either
	// way the picker's sessionStorage flag survives into this fresh mount and
	// reopens Settings at Workspaces, so the person lands where they left off.
	useEffect(() => {
		try {
			if (window.sessionStorage.getItem(WORKSPACE_SWITCH_LAND_KEY) !== '1') return;
			window.sessionStorage.removeItem(WORKSPACE_SWITCH_LAND_KEY);
		} catch {
			return; // storage unavailable — land on the workbench
		}
		setOverlayState('settings');
		setSettingsSection(WORKSPACES_SECTION_ID);
		// eslint-disable-next-line react-hooks/exhaustive-deps -- mount-only: the flag is consumed once per (re)mount
	}, []);

	// --- Settings deep link ----------------------------------------------------
	// `?settings=<section id>` (a server's credential refusal links one as its
	// authUrl): the shell held it at boot, past any sign-in round trip, and the
	// first mount that finds it opens Settings at that section. A section not
	// listed yet (a rich source still loading) is selected once it appears.
	useEffect(() => {
		const section = takeSettingsLink();
		if (!section) return;
		setOverlayState('settings');
		setSettingsSection(section);
	}, []);

	// --- Open-overlay requests from guest apps -------------------------------
	// Guest apps (e.g. home-ui's profile menu) can't reach `setOverlay`
	// directly, so they emit `shell:openOverlay` over the event bus and the
	// shell routes it into the same overlay state the sidebar uses.
	useEffect(() => {
		return ConnectionManager.getInstance().on('shell:openOverlay', ({ id, section }: { id: ShellOverlay; section?: string }) => {
			// Gate to the contracted ids so a stray runtime value can't open a
			// blank modal shell with no page content.
			if (isOpenableOverlay(id)) {
				setOverlay(id);
				if (id === 'settings') setSettingsSection(section);
			}
		});
	}, [setOverlay]);

	// --- Escape key handler --------------------------------------------------
	useEffect(() => {
		/** Closes the Account or Settings overlay when Escape is pressed. */
		const handler = (e: KeyboardEvent) => {
			if (e.key === 'Escape' && overlay !== null) {
				e.preventDefault();
				closeOverlay();
			}
		};
		window.addEventListener('keydown', handler);
		return () => window.removeEventListener('keydown', handler);
	}, [overlay, closeOverlay]);

	// The active app picks how Settings is drawn (the Desktop asks for its own
	// look). The look goes on the scrim as data-rr-look, so everything inside
	// (Settings and the shared pieces it uses) switches from there.
	const look = useShellLook();
	injectSettingsStyles();
	injectLookStyles();

	return (
		<OverlayContext.Provider value={setOverlay}>
			{children}

			{/* Shell-owned overlays render as modal dialogs over client area.
			    Dismissal is deliberate only (design-owner decision 2026-07-08):
			    the close button or Escape — clicking the backdrop must NOT
			    close the dialog. Settings draws its own close
			    (SettingsCloseContext). In the Desktop's look the scrim fades
			    in and the dialog rises, full screen on a phone (settingsStyles). */}
			{overlay !== null && (
				<div className={`rr-ovl-scrim${look === 'desktop' ? ' is-desk' : ''}`} data-rr-look={look}>
					{/* aria-label carries the overlay id (account/settings/…): the
					    dialog itself has no visible heading to reference.
					    data-rr-overlay-root: the dialog IS the owning surface for
					    every `contained` DetailPanel opened inside it — record
					    drawers slide over (and dim) the whole dialog, chrome and
					    nav included. */}
					<div className="rr-ovl-dialog" role="dialog" aria-modal="true" aria-label={overlay} data-rr-overlay-root="1">
						<SettingsCloseContext.Provider value={closeOverlay}>{overlay === 'settings' && <SettingsProvider initialSectionId={settingsSection} />}</SettingsCloseContext.Provider>
					</div>
				</div>
			)}
		</OverlayContext.Provider>
	);
};

// =============================================================================
// CONTEXT — allows Sidebar to trigger overlays
// =============================================================================

const OverlayContext = React.createContext<(overlay: ShellOverlay) => void>(() => {});

/**
 * Hook to get the overlay setter from the OverlayManager context.
 * Used by the Sidebar to open Account/Settings overlays.
 */
export function useOverlay(): (overlay: ShellOverlay) => void {
	return React.useContext(OverlayContext);
}
