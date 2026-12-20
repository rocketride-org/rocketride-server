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
// HOST CHROME CONTEXT — sidebar/status-bar slot registration (shell-internal)
// =============================================================================
//
// INTERNAL plumbing for <AppLayout> — not part of the app-facing surface.
// Apps declare their layout via AppLayout props; AppLayout registers the
// declared nodes here. The shell frame owns two slots filled this way,
// WITHOUT the app having to render into the shell's DOM directly:
//
//   Sidebar content — a ReactNode declared via useSidebarContent(), mounted
//   inside the sidebar's scrolling slot (below the fixed header, above the
//   fixed footer). The slot renders even while the sidebar is collapsed to
//   its icon rail; components inside the node read the collapsed flag via
//   shared's useSidebarCollapsed() and decide their own collapsed form.
//
//   Status-bar content — a ReactNode declared via useStatusBarContent(),
//   mounted inside the shell StatusBar's app slot (between the connection
//   identity on the left and the shell status message on the right). The
//   bar's PRESENCE is content-driven: a non-null registration shows it
//   (AppLayout registers an empty fragment for a bare `showStatus`),
//   nothing registered means no bar. An optional CENTRE node rides the same
//   registration (`useStatusBarContent(node, { center })`) and mounts in the
//   bar's fixed centre column, so it never shifts when the app slot changes.
//
// The registration API lives in a DIFFERENT context than the resolved state
// the shell reads, so that updating the rendered content does NOT re-render
// the registering component (which would otherwise recreate an inline node
// and loop). AppLayout consumes only the STABLE registration API; the shell
// chrome (Sidebar, StatusBar) consumes the resolved STATE.
//
// Registration model — "the currently mounted active view wins":
//   Each hook instance owns a stable token. It registers on mount, syncs on
//   change, and unregisters on unmount, clearing the shared slot only if it is
//   still the current owner (token match). For DocTabs apps only the active
//   tab's view is mounted, so the mounted active view naturally owns the slot;
//   switching tabs unmounts the old view (clears) and mounts the new one
//   (registers). Last registration wins, so mount/unmount ordering during a
//   switch is irrelevant.
// =============================================================================

import React, { createContext, useContext, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import type { ShellSidebarMode, SidebarViewContainer } from '../../types/sidebarChrome';

// =============================================================================
// TYPES
// =============================================================================

/** The app's sidebar chrome declaration riding alongside the content node. */
export interface SidebarChromeOptions {
	/** Declared view containers, or null for the legacy single-node form. */
	views?: SidebarViewContainer[] | null;
	/** Requested sidebar chrome; the frame clamps it to what `views` supports. */
	mode?: ShellSidebarMode | null;
}

/** The resolved chrome state the shell reads to place content. */
export interface HostChromeState {
	/** App-declared sidebar content, or null when none is registered. */
	sidebarContent: ReactNode | null;
	/** App-declared sidebar view containers, or null (legacy single-node form). */
	sidebarViews: SidebarViewContainer[] | null;
	/** App-requested sidebar chrome, or null (classic 'rocketride'). */
	sidebarMode: ShellSidebarMode | null;
	/** App-declared status-bar content, or null when none is registered. */
	statusBarContent: ReactNode | null;
	/** App-declared status-bar centre content, or null when none is registered. */
	statusBarCenter: ReactNode | null;
}

/** The app's status-bar options riding alongside the app-slot node. */
export interface StatusBarChromeOptions {
	/** Node for the bar's centred column, or null for none. */
	center?: ReactNode | null;
}

/** The stable registration API apps call. Identity never changes across renders. */
interface HostChromeApi {
	/** Register/replace the sidebar content owned by `token`. */
	registerSidebarContent: (token: object, content: ReactNode | null, chrome?: SidebarChromeOptions) => void;
	/** Clear the sidebar content if `token` still owns it. */
	unregisterSidebarContent: (token: object) => void;
	/** Register/replace the status-bar content owned by `token`. */
	registerStatusBarContent: (token: object, content: ReactNode | null, options?: StatusBarChromeOptions) => void;
	/** Clear the status-bar content if `token` still owns it. */
	unregisterStatusBarContent: (token: object) => void;
}

// =============================================================================
// CONTEXTS
// =============================================================================
//
// Two contexts, deliberately split: apps consume only the stable API context so
// their re-render is never driven by content updates; the shell chrome consumes
// the state context.
// =============================================================================

/** No-op API used when a hook is called outside a provider (standalone/tests). */
const NOOP_API: HostChromeApi = {
	registerSidebarContent: () => {},
	unregisterSidebarContent: () => {},
	registerStatusBarContent: () => {},
	unregisterStatusBarContent: () => {},
};

/** Empty state used when the reader is mounted outside a provider. */
const EMPTY_STATE: HostChromeState = { sidebarContent: null, sidebarViews: null, sidebarMode: null, statusBarContent: null, statusBarCenter: null };

const HostChromeApiContext = createContext<HostChromeApi>(NOOP_API);
const HostChromeStateContext = createContext<HostChromeState>(EMPTY_STATE);

// =============================================================================
// PROVIDER
// =============================================================================

/** Internal owner-tagged slot registration (shared by both chrome slots). */
interface ContentSlot {
	token: object;
	content: ReactNode | null;
	/** Sidebar slot only: declared view containers (null elsewhere/legacy). */
	views?: SidebarViewContainer[] | null;
	/** Sidebar slot only: requested chrome mode (null elsewhere/legacy). */
	mode?: ShellSidebarMode | null;
	/** Status-bar slot only: the centred node (null elsewhere/none). */
	center?: ReactNode | null;
}

/**
 * Provides the host-chrome registration API and resolved state to the shell
 * subtree. Mounted once by {@link ShellLayout} so it wraps BOTH the sidebar and
 * the client area (where the active app registers from).
 *
 * @param props.children - The shell layout subtree.
 */
export const HostChromeProvider: React.FC<{ children: ReactNode }> = ({ children }) => {
	// --- Owner-tagged slot state -------------------------------------------
	const [sidebarSlot, setSidebarSlot] = useState<ContentSlot | null>(null);
	const [statusBarSlot, setStatusBarSlot] = useState<ContentSlot | null>(null);

	// --- Stable registration API (identity fixed for the provider's life) ---
	const api = useMemo<HostChromeApi>(() => ({
		registerSidebarContent: (token, content, chrome) => {
			// Replace only when the owner changed or any declared identity
			// changed (node, views array, mode), so a stable declaration
			// registered repeatedly does not churn the chrome.
			const views = chrome?.views ?? null;
			const mode = chrome?.mode ?? null;
			setSidebarSlot((cur) => (
				cur && cur.token === token && cur.content === content && cur.views === views && cur.mode === mode
					? cur
					: { token, content, views, mode }
			));
		},
		unregisterSidebarContent: (token) => {
			// Clear only if this token still owns the slot (last-writer-wins).
			setSidebarSlot((cur) => (cur && cur.token === token ? null : cur));
		},
		registerStatusBarContent: (token, content, options) => {
			// Same dedupe rule as the sidebar slot (owner, node and centre node).
			const center = options?.center ?? null;
			setStatusBarSlot((cur) => (cur && cur.token === token && cur.content === content && cur.center === center ? cur : { token, content, center }));
		},
		unregisterStatusBarContent: (token) => {
			// Same last-writer-wins clearing rule as the sidebar slot.
			setStatusBarSlot((cur) => (cur && cur.token === token ? null : cur));
		},
	}), []);

	// --- Resolved state the shell chrome consumes --------------------------
	const state = useMemo<HostChromeState>(() => ({
		sidebarContent: sidebarSlot ? sidebarSlot.content : null,
		sidebarViews: sidebarSlot?.views ?? null,
		sidebarMode: sidebarSlot?.mode ?? null,
		statusBarContent: statusBarSlot ? statusBarSlot.content : null,
		statusBarCenter: statusBarSlot?.center ?? null,
	}), [sidebarSlot, statusBarSlot]);

	return (
		<HostChromeApiContext.Provider value={api}>
			<HostChromeStateContext.Provider value={state}>
				{children}
			</HostChromeStateContext.Provider>
		</HostChromeApiContext.Provider>
	);
};

// =============================================================================
// READER HOOK (shell chrome)
// =============================================================================

/**
 * Reads the resolved host-chrome state. Consumed by the shell's Sidebar to
 * place app-declared content. NOT for apps.
 *
 * @returns The current {@link HostChromeState}.
 */
export function useHostChromeState(): HostChromeState {
	return useContext(HostChromeStateContext);
}

// =============================================================================
// REGISTRATION HOOK (apps)
// =============================================================================

/**
 * Register the shell sidebar content (shell-internal — AppLayout's plumbing).
 *
 * Passing a node mounts it inside the sidebar's scrolling slot; passing
 * `null` (or unmounting) withdraws it. When nothing is registered the shell
 * renders no sidebar and the client area spans full width.
 *
 * Collapse contract: the node stays mounted while the sidebar is collapsed to
 * its icon rail. Components inside it read shared's `useSidebarCollapsed()`
 * and choose their collapsed form (SidebarMenu iconifies; free-form content
 * typically returns null).
 *
 * Mode declaration: the optional `chrome` argument carries the app's view
 * containers and requested sidebar mode (AppLayout's `sidebarViews` /
 * `sidebarMode` props). Omitting it declares the legacy single-node form,
 * which the frame renders as the classic 'rocketride' column.
 *
 * @param content - The sidebar node to mount, or null to declare nothing.
 * @param chrome - Optional view-container/mode declaration riding with it.
 */
export function useSidebarContent(content: ReactNode | null, chrome?: SidebarChromeOptions): void {
	const api = useContext(HostChromeApiContext);
	// Stable per-instance ownership token for last-writer-wins arbitration.
	const tokenRef = useRef<object>({});

	// Clear this instance's registration on unmount only (not on every change),
	// so switching content never flashes an empty slot.
	useLayoutEffect(() => {
		const token = tokenRef.current;
		return () => api.unregisterSidebarContent(token);
	}, [api]);

	// Sync the current declaration into the slot whenever any part changes.
	// The provider dedupes by identity, so stable nodes/arrays register once.
	const views = chrome?.views ?? null;
	const mode = chrome?.mode ?? null;
	useLayoutEffect(() => {
		api.registerSidebarContent(tokenRef.current, content ?? null, { views, mode });
	}, [api, content, views, mode]);
}

/**
 * Register the shell status-bar content (shell-internal — AppLayout's
 * plumbing).
 *
 * Mirrors {@link useSidebarContent}: passing a node mounts it in the
 * StatusBar's app slot (between the connection identity and the shell status
 * message); passing `null` (or unmounting) withdraws it. The bar's presence
 * is content-driven: a non-null node (even an empty fragment) shows the bar,
 * nothing registered means no bar.
 *
 * Same ownership model as the sidebar slot: the mounted active view wins.
 *
 * The optional `options.center` node mounts in the bar's centred column. It
 * rides the same registration, so it has the same owner and lifetime.
 *
 * @param content - The status-bar node to mount, or null to declare nothing.
 * @param options - Optional centre node riding with it.
 */
export function useStatusBarContent(content: ReactNode | null, options?: StatusBarChromeOptions): void {
	const api = useContext(HostChromeApiContext);
	// Stable per-instance ownership token for last-writer-wins arbitration.
	const tokenRef = useRef<object>({});

	// Clear this instance's registration on unmount only (not on every change),
	// so switching content never flashes an empty slot.
	useLayoutEffect(() => {
		const token = tokenRef.current;
		return () => api.unregisterStatusBarContent(token);
	}, [api]);

	// Sync the current content into the slot whenever it changes. The provider
	// dedupes by node identity, so a stable node registers once.
	const center = options?.center ?? null;
	useLayoutEffect(() => {
		api.registerStatusBarContent(tokenRef.current, content ?? null, { center });
	}, [api, content, center]);
}
