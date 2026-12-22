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
// SHELL LAYOUT — four-zone layout with workspace context
// =============================================================================
//
// ┌──────────┬─────────────────────────┬────────────┐
// │          │                         │            │
// │ Sidebar  │      Client Area        │   Debug    │
// │          │                         │  (ALT+D)   │
// │          │                         │            │
// ├──────────┴─────────────────────────┴────────────┤
// │ ● Connected    Ready                  Ln 1 Col 1│
// └──────────────────────────────────────────────────┘
// =============================================================================

import React, { useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { ShellIdentityContext } from '../../hooks/useAuthUser';
import { useWorkspace } from '../workspace/WorkspaceContext';
import { PrefsProvider } from '../contexts/PrefsContext';
import { ConnectionManager } from '../../connection/connection';
import { isDevPreviewPending, isDevPreviewPage, previewLockedAppId, devPreviewHoldRemainingMs, isDevRemote, DEV_REMOTE_TIMEOUT_MS, loadedRegistryVersion } from '../../util/appLoader';
import { ShellApiConfigProvider } from '../../connection/ShellApiConfigContext';
import { AppErrorBoundary } from './AppErrorBoundary';
import { OverlayManager, useOverlay } from './OverlayManager';
import { HostChromeProvider, useHostChromeState } from './HostChromeContext';
import { AppFrame } from './AppFrame';
import { AppClientScope } from '../../connection/appClient';
import RocketRideWordmark from '../../assets/icons/RocketRideWordmark';
import Sidebar, { useHasSidebarContent } from './Sidebar';
import SidebarWorkbench from './SidebarWorkbench';
import { BxMenu } from '../BoxIcon';
import { useIsCompact } from '../../hooks/useIsCompact';
import { CompactNavProvider, useCompactNav } from './CompactNavContext';
import StatusBar from './StatusBar';
import LoadingScreen from './LoadingScreen';
import DebugPanel from './DebugPanel';
import { ConsentBannerHost } from '../../telemetry/ConsentBannerHost';
import { TelemetryProvider } from '../../telemetry/TelemetryContext';
import { appReporter } from '../../telemetry/host';
import { ConnectionErrorBanner } from './ConnectionErrorBanner';
import { ToastHost } from '../toast/Toast';
import { SignedOutScreen } from './SignedOutScreen';
import { AuthPhase } from '../../types/connection';
import { isFramedShell, tabSession, updateTabSession } from '../../util/devGate';
import { explainUnbuiltApp, type UnbuiltAppText } from '../../util/unbuiltApp';
import { awaitsSubscription, checkoutAppOf, checkoutFallback } from '../../util/appServing';

/**
 * Whether the tab's auth phase demands the signed-out SURFACE instead of an
 * auto-started login: an explicit sign-out (SIGNED_OUT), or a sign-in that
 * launched and never completed — AUTHORIZING read by a document that did
 * NOT start the launch itself (isSignInRedirectPending covers the window
 * between launching and the redirect unloading the page).
 */
function signedOutSurfaceHeld(): boolean {
	const cm = ConnectionManager.getInstance();
	const phase = cm.getConnectionStatus().authPhase;
	if (phase === AuthPhase.SIGNED_OUT) return true;
	return phase === AuthPhase.AUTHORIZING && !cm.isSignInRedirectPending();
}
import { getPrerenderedCapture } from '../../util/prerenderFallback';
import type { ShellConfig } from '../workspace/types';
import type { ShellSidebarMode } from '../../types/sidebarChrome';
import { commonStyles } from '../../themes/styles';

// =============================================================================
// APP-LOAD ERROR CLASSIFICATION
// =============================================================================

/**
 * True for the stale-platform failure class: shared-module negotiation
 * breakage (and the TDZ artifact a failed first attempt leaves behind).
 * Usually the PAGE outlived a platform rebuild — the live MF runtime
 * negotiated against bundles since replaced on disk — which one reload
 * fixes; only when it recurs immediately is the bundle truly mismatched.
 *
 * @param raw - The raw error message recorded by WorkspaceContext.
 * @returns True when the failure is shared-module/TDZ shaped.
 */
function isStalePlatformError(raw: string): boolean {
	return /RUNTIME-012|shared module|shareKey|before initialization/i.test(raw);
}

/**
 * Translate a raw app-load error into a user-facing explanation. The raw
 * text (module-federation / webpack internals) remains available behind the
 * error view's "Show Details" button for debugging. Every app reaching this
 * HAS a manifest entry (unknown ids get the not-found surface instead), so a
 * failure here is a build or delivery problem, never "no such app".
 *
 * @param raw - The raw error message recorded by WorkspaceContext.
 * @param name - Display name of the app that failed.
 * @param dev - True when the app loads from an App Builder dev build.
 * @returns Plain-language explanation of the failure.
 */
function friendlyLoadError(raw: string, name: string, dev: boolean): string {
	// Shared-module negotiation failures — and the TDZ artifact a failed first
	// attempt leaves behind — mean the bundle was built against a different
	// platform build than the one now serving it.
	if (isStalePlatformError(raw)) {
		return `${name} was built for a different version of the platform and needs to be rebuilt or redeployed.`;
	}
	// The dev-preview hold expired with no registration from App Builder.
	if (/did not register within/i.test(raw)) {
		return `No dev build of ${name} arrived from App Builder. Check App Builder's Console pane for build errors.`;
	}
	// WorkspaceContext's own validation messages are already human-readable.
	if (/missing its UI|requires shell API/i.test(raw)) return raw;
	// A dev build that registered but would not load: the build is the suspect.
	if (dev) {
		return `The dev build of ${name} failed to load. Check App Builder's Console pane for build errors.`;
	}
	// Network-shaped failures: the listed app's bundle could not be fetched.
	if (/failed to load within|failed to fetch|load(ing)? script|ChunkLoadError|404/i.test(raw)) {
		return `${name} is listed on this server, but its files could not be loaded. Its build may have failed or not finished deploying, or the server may be unreachable.`;
	}
	return `${name} failed to start.`;
}

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	shell: {
		display: 'flex',
		flexDirection: 'column',
		height: '100%',
	} as CSSProperties,
	main: {
		display: 'flex',
		flex: 1,
		minHeight: 0,
	} as CSSProperties,
	clientArea: {
		display: 'flex',
		flexDirection: 'column',
		flex: 1,
		minWidth: 0,
		minHeight: 0,
	} as CSSProperties,
	appLoading: {
		display: 'flex',
		flex: 1,
		alignItems: 'center',
		justifyContent: 'center',
		color: 'var(--rr-text-secondary)',
		fontFamily: 'var(--rr-font-family)',
		fontSize: 13,
	} as CSSProperties,
	// Load-failure state — fills the same client-area slot as appLoading but
	// stacks a title/message/Retry, mirroring AppErrorBoundary's error screen.
	appLoadError: {
		display: 'flex',
		flex: 1,
		flexDirection: 'column',
		alignItems: 'center',
		justifyContent: 'center',
		gap: 16,
		padding: 40,
		fontFamily: 'var(--rr-font-family)',
		color: 'var(--rr-text-primary)',
		backgroundColor: 'var(--rr-bg-default)',
		textAlign: 'center',
	} as CSSProperties,
	appLoadErrorTitle: {
		fontSize: 18,
		fontWeight: 700,
		color: 'var(--rr-color-error, #ef4444)',
	} as CSSProperties,
	appLoadErrorMessage: {
		fontSize: 13,
		color: 'var(--rr-text-secondary)',
		maxWidth: 480,
		lineHeight: 1.6,
		wordBreak: 'break-word',
	} as CSSProperties,
	appLoadErrorButton: {
		...commonStyles.buttonPrimary,
		padding: '8px 20px',
		fontWeight: 600,
	} as CSSProperties,
	appLoadErrorButtonSecondary: {
		padding: '8px 20px',
		fontWeight: 600,
		fontSize: 13,
		borderRadius: 6,
		border: '1px solid var(--rr-border)',
		backgroundColor: 'transparent',
		color: 'var(--rr-text-secondary)',
		cursor: 'pointer',
		fontFamily: 'var(--rr-font-family)',
	} as CSSProperties,
	appLoadErrorActions: {
		display: 'flex',
		gap: 10,
		marginTop: 8,
	} as CSSProperties,
	/** Backdrop for the load-failure modal shown over the active app. */
	loadFailureBackdrop: {
		...commonStyles.modalOverlay,
		zIndex: 1200,
	} as CSSProperties,
	/** Dialog card for the load-failure modal. */
	loadFailureDialog: {
		display: 'flex',
		flexDirection: 'column',
		alignItems: 'center',
		gap: 16,
		padding: '28px 32px',
		maxWidth: 620,
		borderRadius: 12,
		border: '1px solid var(--rr-border)',
		backgroundColor: 'var(--rr-bg-paper)',
		boxShadow: '0 12px 40px rgba(0,0,0,0.25)',
		fontFamily: 'var(--rr-font-family)',
		textAlign: 'center' as const,
	} as CSSProperties,
	/** Raw error text panel behind the "Show Details" button. */
	appLoadErrorDetails: {
		margin: 0,
		maxWidth: 640,
		maxHeight: 240,
		overflow: 'auto',
		padding: '12px 14px',
		borderRadius: 8,
		border: '1px solid var(--rr-border)',
		backgroundColor: 'var(--rr-bg-surface-alt)',
		color: 'var(--rr-text-secondary)',
		fontSize: 12,
		fontFamily: 'var(--rr-font-mono, monospace)',
		textAlign: 'left' as const,
		whiteSpace: 'pre-wrap' as const,
		wordBreak: 'break-word' as const,
	} as CSSProperties,
	overlayContainer: {
		position: 'relative',
		display: 'flex',
		flexDirection: 'column',
		flex: 1,
		minWidth: 0,
		minHeight: 0,
	} as CSSProperties,
	/** Faint brand wordmark pinned to the client area's lower-left; shown only
	    while a chrome-less (no sidebar AND no status bar) app owns the client
	    area. The wrapper carries the theme text color so the SVG
	    (fill=currentColor) tracks theme changes without a palette-mode
	    observer. */
	fullScreenWatermark: {
		position: 'absolute',
		left: 16,
		bottom: 12,
		opacity: 0.15,
		pointerEvents: 'none',
		color: 'var(--rr-text-primary)',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Props for the ShellLayout component.
 */
export interface ShellLayoutProps {
	/** Shell configuration (with identity merged in). */
	config: ShellConfig;
	/** Whether the RocketRide WebSocket is open. */
	isConnected: boolean;
	/** Current status bar message. */
	statusMessage: string | null;
	/** Whether to hide the app switcher in sidebar. */
	hideAppSwitcher?: boolean;
	/** Default app ID (home or hello). */
	defaultAppId: string;
}

/**
 * Four-zone shell layout that renders the active app, sidebar, status bar,
 * and debug panel.
 *
 * Reads workspace state to determine the active app and mounts the app's
 * `<App />` component in the client area and `<Sidebar />` in the sidebar zone.
 *
 * Wraps content in OverlayManager so shell-owned overlays (Account, Settings)
 * can render over the client area.
 */
export const ShellLayout: React.FC<ShellLayoutProps> = ({
	config, isConnected, statusMessage, hideAppSwitcher, defaultAppId,
}) => {
	const { loaded, seeded, appLoading, prefs, updatePrefs, activeAppId, loadedApps, settings, appManifest, appLoadErrors, retryApp, loadFailure, dismissLoadFailure } = useWorkspace();

	// --- The navigation, when there is no room for a column ------------------
	// Below the breakpoint the sidebar leaves the flex row and becomes a drawer
	// over the client area. The state lives here because this is the one place
	// that can hand the same answer to the sidebar and to the hamburger; two
	// subscriptions to one media query can disagree for a frame mid-drag, and a
	// sidebar that thinks it is a drawer while the layout thinks it is a column
	// renders a blank screen.
	const isCompact = useIsCompact();
	const [drawerOpen, setDrawerOpen] = useState(false);

	// Crossing the breakpoint, either way, puts the drawer away. It cannot race a
	// deliberate open — nobody is tapping the hamburger at the instant a window
	// crosses 1024 — so no "the user meant it" latch is needed, and the desktop
	// rail state is never written, so coming back up restores exactly the column
	// that was left behind.
	useEffect(() => {
		setDrawerOpen(false);
		if (isCompact) ConnectionManager.getInstance().emit('shell:sidebarCollapsing', {});
	}, [isCompact]);

	// Anything that moves the user somewhere else closes it. `shell:switchApp`
	// and `shell:openOverlay` are the two that matter; `shell:sidebarCollapsing`
	// is here so an app that navigates internally can ask for the same thing
	// using an event that already exists, rather than a new API.
	useEffect(() => {
		if (!isCompact) return undefined;
		const bus = ConnectionManager.getInstance();
		const close = () => setDrawerOpen(false);
		const offs = [
			bus.on('shell:switchApp', close),
			bus.on('shell:openOverlay', close),
			bus.on('shell:viewActivated', close),
		];
		return () => offs.forEach((off) => off?.());
	}, [isCompact]);

	// The app changing is a navigation even when no event announced it.
	useEffect(() => {
		setDrawerOpen(false);
	}, [activeAppId]);

	// Escape, while it is open. `defaultPrevented` first: a dialog above the
	// drawer — a DetailPanel at z-index 1500, a confirm — has already handled
	// the key, and closing the nav underneath it would be the wrong answer.
	useEffect(() => {
		if (!isCompact || !drawerOpen) return undefined;
		const onKey = (event: KeyboardEvent) => {
			if (event.key === 'Escape' && !event.defaultPrevented) setDrawerOpen(false);
		};
		document.addEventListener('keydown', onKey);
		return () => document.removeEventListener('keydown', onKey);
	}, [isCompact, drawerOpen]);

	const compactNav = useMemo(
		() => ({ isCompact, drawerOpen, requestClose: () => setDrawerOpen(false) }),
		[isCompact, drawerOpen],
	);

	// The ONE workspace-prefs accessor (getPref/setPref) handed to every app and
	// overlay the shell renders — the same API the canvas uses via ProjectView.
	// Reads/writes the active app's prefs bag; updatePrefs persists it.
	const prefsApi = useMemo(
		() => ({
			getPref: (key: string): unknown => prefs[key],
			setPref: (key: string, value: unknown): void => updatePrefs({ [key]: value }),
		}),
		[prefs, updatePrefs],
	);

	// Technical-details panel on the app-load error view; collapses whenever
	// the active app changes so a stale trace never shows for a new app.
	const [showErrorDetails, setShowErrorDetails] = useState(false);
	useEffect(() => { setShowErrorDetails(false); }, [activeAppId]);

	// Load-failure modal's own details toggle (the page view and the modal can
	// coexist), reset whenever a new failure arrives.
	const [showModalDetails, setShowModalDetails] = useState(false);
	useEffect(() => { setShowModalDetails(false); }, [loadFailure]);

	// ── Stale-build self-heal ─────────────────────────────────────────────
	// A stale-platform load failure (isStalePlatformError) usually means this
	// PAGE outlived a platform rebuild: bundles were replaced on disk under a
	// live MF runtime, and one reload brings host + remotes back coherent.
	// Reload ONCE automatically instead of stranding the user on the
	// "rebuilt or redeployed" dialog; a sessionStorage guard ensures that if
	// the SAME app fails the same way right after that reload — a REAL
	// contract mismatch — the dialog shows as before. If storage is
	// unavailable the guard cannot prevent a reload loop, so don't auto-heal.
	const [autoReloading, setAutoReloading] = useState(false);
	useEffect(() => {
		const failedAppId = loadFailure?.appId ?? (appLoadErrors[activeAppId] ? activeAppId : null);
		if (!failedAppId) return;
		if (!isStalePlatformError(appLoadErrors[failedAppId] ?? '')) return;
		try {
			// Guard keyed PER APP (appId → last-reload epoch ms): a single
			// {appId, at} record let alternating failures defeat the guard —
			// after reloading for app A, a stale failure of app B overwrote the
			// record, and A's next failure no longer matched, looping inside the
			// 60s window. A per-app map gives every app its own cooldown, so a
			// SAME-app failure right after its reload (a REAL contract mismatch)
			// still surfaces the dialog while distinct apps can't reset each
			// other's guard.
			const guard = JSON.parse(sessionStorage.getItem('rr.staleReload') ?? '{}') as Record<string, number>;
			const lastReload = guard[failedAppId];
			if (typeof lastReload === 'number' && Date.now() - lastReload < 60_000) return;
			guard[failedAppId] = Date.now();
			sessionStorage.setItem('rr.staleReload', JSON.stringify(guard));
		} catch {
			return;
		}
		console.log('[SL] stale platform bundle for', failedAppId, '— auto-reloading once to resync');
		setAutoReloading(true);
		window.location.reload();
	}, [appLoadErrors, activeAppId, loadFailure]);

	/**
	 * Retry from the load-failure modal: re-attempts the load (retryApp tears
	 * down the failed container first); on success closes the modal and
	 * completes the switch the user originally asked for.
	 */
	const handleModalRetry = async () => {
		if (!loadFailure) return;
		const ok = await retryApp(loadFailure.appId);
		if (ok) {
			dismissLoadFailure();
			// With the parameters of the switch that failed: a retried agent
			// launch opens its host app bound to the agent, not the bare host
			ConnectionManager.getInstance().emit('shell:switchApp', { appId: loadFailure.appId, ...(loadFailure.params ? { params: loadFailure.params } : {}) });
		}
	};

	// --- Merge API config: build-time config + effective settings -------------
	// `settings` from useWorkspace() is already the EFFECTIVE map (declared
	// defaults overlaid with the user's overrides via the settings registry),
	// so no per-key default collection or per-app override resolution is needed
	// here. ShellApiConfig is an env-style string map handed to remote apps, so
	// typed setting values (number/boolean) are coerced to strings at this
	// boundary — the one place the two representations meet.
	const mergedApiConfig = useMemo(
		() => ({
			...config.apiConfig,
			...Object.fromEntries(
				Object.entries(settings).map(([key, value]) => [key, String(value)]),
			),
		}),
		[config.apiConfig, settings],
	);

	// --- Active app descriptor (undefined while loading) ---------------------
	const activeApp = loadedApps[activeAppId];

	// --- Active app mount contract -------------------------------------------
	// Mounting is AppFrame's job: the descriptor's ONE `app` component is
	// rendered raw, and the app declares its layout via <AppLayout> props
	// (sidebar presence, status bar). The layout only needs to know whether
	// there is an app UI at all.
	const hasAppUi = !!activeApp?.app;

	// --- First-content latch --------------------------------------------------
	// True once the client area has EVER had something real to show (the app,
	// or a terminal error surface). Until then the whole layout stays on the
	// full-screen boot rocket: rendering the chrome skeleton around a loading
	// client area made startup a chrome-pop followed by an app-pop instead of
	// one cut from "loading" to "ready". A ref, not state — it is a render
	// latch that must flip in the SAME render that first has content, and it
	// never flips back (later app SWITCHES keep the chrome and show the
	// in-pane rocket, as before).
	const firstContentRef = useRef(false);
	// Latches true once real app UI has mounted, so a later app-switch/reconnect
	// dip (hasAppUi false) never re-shows the one-shot prerendered capture.
	const hadAppUiRef = useRef(false);

	// --- Debug panel state (ALT+D toggle) ------------------------------------
	const [debugOpen, setDebugOpen] = useState(false);
	// Watchdog latch: set when the client area has shown the boot rocket past a
	// grace period without ever resolving to real content (a mounted app, a
	// load error, or the not-found surface). Flips the render off the endless
	// spinner and onto a diagnostic surface — see the watchdog effect and the
	// loading guard below.
	const [bootStalled, setBootStalled] = useState(false);

	// --- ALT+D keyboard handler ----------------------------------------------
	useEffect(() => {
		/** Toggles the debug panel when ALT+D is pressed. */
		const handler = (e: KeyboardEvent) => {
			if (e.altKey && (e.key === 'd' || e.key === 'D')) {
				e.preventDefault();
				setDebugOpen((prev) => !prev);
			}
		};
		window.addEventListener('keydown', handler);
		return () => window.removeEventListener('keydown', handler);
	}, []);

	// --- Apply theme on load and when it changes -----------------------------
	useEffect(() => {
		if (!loaded) return;
		config.themeConfig.onThemeChange?.(prefs.theme);
	// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [loaded, prefs.theme]);

	// --- Ctrl+S forwarding ---------------------------------------------------
	useEffect(() => {
		/** Intercepts Ctrl+S / Cmd+S for Documents save handling. */
		const handler = (e: KeyboardEvent) => {
			if ((e.ctrlKey || e.metaKey) && e.key === 's') {
				e.preventDefault();
				window.dispatchEvent(new CustomEvent('tab:save'));
			}
		};
		window.addEventListener('keydown', handler);
		return () => window.removeEventListener('keydown', handler);
	}, []);

	// --- Identity for passing to app components ------------------------------
	const identity = useContext(ShellIdentityContext);

	// --- Auth gate: auto-trigger login for authenticated apps ----------------
	const activeManifest = appManifest.find((m) => m.id === activeAppId);
	// Every registered app id, so an app's telemetry alias cannot take another app's stamp.
	const registeredAppIds = useMemo(() => appManifest.map((m) => m.id), [appManifest]);
	const authGateTriggeredRef = useRef<string | null>(null);

	// Remember the locked app's identity WHILE the manifest is in hand: the
	// anonymous manifest omits auth-required apps, so after a logout the
	// signed-out/loading surfaces would otherwise regress to the raw app id
	// and a monogram. Persisted in the tab session, beside the lock itself.
	useEffect(() => {
		if (!activeManifest || activeManifest.id !== tabSession().appId) return;
		if (tabSession().appName === activeManifest.name && tabSession().appIcon === activeManifest.icon) return;
		updateTabSession({ appName: activeManifest.name, appIcon: activeManifest.icon });
	}, [activeManifest]);

	useEffect(() => {
		// No logout-transition suppression needed here: logout() writes
		// AuthPhase.SIGNED_OUT synchronously before identity clears, so the
		// phase check below already holds the gate through the gap that the
		// old suppressGateRef ref-dance papered over.

		// Only gate when the manifest is loaded and explicitly requires auth.
		// Skip for the default app (home/hello) — it must always be accessible.
		// A latched connection failure owns the recovery UX: while the banner is
		// showing (network down / session expired), bouncing the visitor into an
		// OAuth redirect would hide it — and with the server unreachable the
		// redirect can't complete anyway. The banner's actions restart the flow.
		// A FRESH signed-out encounter with an auth-required app goes
		// straight to the login flow — a page that says "you need to log in"
		// on first run is a detour, not a gate. The signed-out SURFACE is
		// reserved for the two states where auto-login would be hostile: an
		// explicit sign-out in this tab (the person is usually terminating
		// the app), and an initiated sign-in that never completed (Back from
		// the IdP — re-firing would trap them in a redirect loop).
		const failureLatched = !!ConnectionManager.getInstance().getConnectionStatus().lastFailure;
		if (!identity && !failureLatched && !signedOutSurfaceHeld() && activeManifest && activeManifest.authenticated !== false && activeAppId !== defaultAppId) {
			if (authGateTriggeredRef.current === activeAppId) return;
			authGateTriggeredRef.current = activeAppId;
			ConnectionManager.getInstance().emit('shell:loginRequest', { appId: activeAppId, auto: true });
		} else {
			authGateTriggeredRef.current = null;
		}
	}, [identity, activeAppId, activeManifest, defaultAppId]);

	// --- Subscription gate: auto-trigger checkout for subscription apps ------
	// Fires for EVERY status the server does not serve a subscription app
	// under (never subscribed, past due, canceled, first payment not made):
	// the bundle is withheld for all of them, so each leads to the one
	// checkout path instead of a load that can only fail.
	const subGateTriggeredRef = useRef<string | null>(null);
	const subGateActive = identity
		&& activeManifest
		&& activeAppId !== defaultAppId
		&& awaitsSubscription(activeManifest);

	useEffect(() => {
		// When a logged-in user navigates to an app their organization is not
		// subscribed to, open the checkout flow automatically. Skip the default app (always accessible).
		if (subGateActive && activeManifest) {
			if (subGateTriggeredRef.current === activeAppId) return;
			subGateTriggeredRef.current = activeAppId;
			// The checkout is the app's own, or the platform plan's for a dev
			// tool (checkoutAppOf). AppManifestEntry structurally satisfies the
			// minimal ShellAppEntry contract, so it is passed directly.
			ConnectionManager.getInstance().emit('shell:subscribe', { app: checkoutAppOf(activeManifest) });
		} else {
			subGateTriggeredRef.current = null;
		}
	}, [subGateActive, activeAppId, activeManifest]);

	// A dismissed checkout must not leave the user on an app that has no
	// bundle to show. The last active app that WAS served is remembered; when
	// the checkout of the active, still-withheld app is closed without a
	// purchase, the shell switches back to it while it is another app and is
	// still served, else home (checkoutFallback). A withheld dev tool's
	// checkout is the platform plan's (checkoutAppOf), so the dismissed id is
	// matched against the active app's checkout, not the active app.
	const lastServedAppRef = useRef<string | null>(null);
	useEffect(() => {
		if (activeManifest && !awaitsSubscription(activeManifest)) lastServedAppRef.current = activeAppId;
	}, [activeAppId, activeManifest]);
	useEffect(() => {
		const cm = ConnectionManager.getInstance();
		return cm.on('shell:checkoutDismissed', ({ appId }: { appId: string }) => {
			if (!activeManifest || appId !== checkoutAppOf(activeManifest).id || !awaitsSubscription(activeManifest)) return;
			cm.emit('shell:switchApp', { appId: checkoutFallback(lastServedAppRef.current, activeAppId, appManifest) });
		});
	}, [activeAppId, activeManifest, appManifest]);

	// --- Boot watchdog -------------------------------------------------------
	// The client area must always resolve to SOMETHING — a mounted app, a load
	// error, or the not-found surface. A seed/manifest that never completes
	// would otherwise strand the user on the boot rocket forever with no
	// explanation. If no first content has appeared after a grace period, latch
	// bootStalled so the render falls through to a diagnostic surface instead
	// of spinning indefinitely. Harmless once content exists: firstContentRef
	// short-circuits the timer, and the real-content branches take precedence
	// over the stalled fallthrough.
	const BOOT_STALL_MS = 15_000;
	useEffect(() => {
		if (firstContentRef.current || bootStalled) return;
		const timer = setTimeout(() => {
			if (!firstContentRef.current) setBootStalled(true);
		}, BOOT_STALL_MS);
		return () => clearTimeout(timer);
	}, [loaded, seeded, activeAppId, hasAppUi, bootStalled]);

	// --- Dev-preview hold ----------------------------------------------------
	// A pending dev preview counts as still-loading: its registration
	// self-corrects when the embedder's injection lands (see the client-area
	// branch below). The hold ends on a CLOCK, not an event — a registration
	// that never comes fires nothing — so re-render when it expires and let
	// the real outcome (the not-found surface, the load error) replace the
	// splash. The tick re-arms the timer should it fire a hair early.
	const devPending = isDevPreviewPending(activeAppId);
	const [devHoldTick, setDevHoldTick] = useState(0);
	useEffect(() => {
		if (!devPending) return;
		const timer = setTimeout(() => setDevHoldTick((n) => n + 1), devPreviewHoldRemainingMs());
		return () => clearTimeout(timer);
	}, [devPending, devHoldTick]);

	// --- Unresolvable app ----------------------------------------------------
	// The active app id resolves to nothing on this server. Gated on a SETTLED
	// signal so it never fires during the brief empty-while-loading window:
	//   • appManifest.length > 0 — the manifest loaded and has no such id
	//     (a stale per-tab session id, or a renamed/removed app), OR
	//   • loaded — the workspace finished hydrating with an empty manifest, OR
	//   • bootStalled — the watchdog gave up waiting (a manifest that never
	//     arrived, e.g. the SaaS home app on a server built without it).
	// loadDescriptor returns false silently for unknown ids, so without this
	// the user is stranded on the boot rocket forever.
	const activeAppUnresolvable = !devPending && !activeManifest
		&& (appManifest.length > 0 || loaded || bootStalled);
	// An App Builder preview's locked app that is unresolvable once the hold
	// is over never received its dev build either — say that, not just
	// "unknown id", so a broken dev session and a wrong id read differently.
	const devLockedApp = isDevPreviewPage() && previewLockedAppId() === activeAppId;
	// Name the failure in the console too: App Builder mirrors it into its
	// Console pane, and it is the only trace a headless failure leaves.
	const warnedUnresolvableRef = useRef(new Set<string>());
	useEffect(() => {
		if (!activeAppUnresolvable || warnedUnresolvableRef.current.has(activeAppId)) return;
		warnedUnresolvableRef.current.add(activeAppId);
		console.warn(devLockedApp
			? `[shell] cannot resolve app "${activeAppId}": no dev build arrived from App Builder within ${DEV_REMOTE_TIMEOUT_MS / 1000}s, and this server has no published app with that id`
			: `[shell] cannot resolve app "${activeAppId}": this server has no app with that id`);
	}, [activeAppUnresolvable, activeAppId, devLockedApp]);

	// The manifest omits an app until one of its versions builds, so ask the
	// version rail why. Only the developer org gets rows back; everyone else
	// keeps the plain "App not found".
	const [unbuilt, setUnbuilt] = useState<{ appId: string; text: UnbuiltAppText | null } | null>(null);
	// isConnected re-runs the lookup when a client arrives after the screen shows.
	const askRail = activeAppUnresolvable && !devLockedApp && activeAppId !== defaultAppId && !!identity && isConnected;
	useEffect(() => {
		const client = askRail ? ConnectionManager.getInstance().getClient() : undefined;
		if (!client) return;
		let current = true;
		client
			.listDeployments(activeAppId)
			.then((rail) => {
				if (current) setUnbuilt({ appId: activeAppId, text: explainUnbuiltApp(activeAppId, rail) });
			})
			.catch((err) => console.warn(`[shell] cannot read the version rail of "${activeAppId}"`, err));
		return () => {
			current = false;
		};
	}, [askRail, activeAppId]);
	const unbuiltText = unbuilt?.appId === activeAppId ? unbuilt.text : null;

	// --- Loading guard -------------------------------------------------------
	// Workspace still hydrating: hold the SAME phase-anchored rocket as the
	// boot LoadingScreen — returning null here put a blank frame between two
	// otherwise-continuous loading screens. Once the watchdog latches, stop
	// holding here so the render can reach the diagnostic surface below.
	// Prerendered capture (SEO): until real app UI exists, re-render the captured
	// content into #root instead of the boot rocket or the connection-error
	// surface — so a JS-rendering crawler that can't open the WebSocket keeps the
	// good content (not a Soft 404). `display:contents` keeps the captured nodes
	// in #root's layout context. Real, non-prerendered loads have no capture and
	// fall through unchanged. Once app UI mounts, React replaces this.
	if (hasAppUi) hadAppUiRef.current = true;
	if (!hadAppUiRef.current) {
		const captured = getPrerenderedCapture();
		if (captured) return <div style={{ display: 'contents' }} dangerouslySetInnerHTML={{ __html: captured }} />;
	}
	if (!loaded && !seeded && !bootStalled) return <LoadingScreen />;


	// First boot: stay full-screen on the rocket until the first activation
	// resolves to real content — the mounted app, a terminal error surface
	// (load failure, unknown app id) that the user must see, or the dev
	// tab's signed-out surface (an app that cannot render without identity
	// would otherwise hold the rocket forever).
	const hasFirstContent =
		hasAppUi ||
		(!devPending && !!appLoadErrors[activeAppId]) ||
		activeAppUnresolvable;
	// THE auth render gate, one invariant: an auth-required app renders
	// NOTHING without an identity. No prediction of what the gate effect
	// will do — signed-out/abandoned shows the signed-out page, everything
	// else holds the loading screen until the auto-login navigates away.
	// A MISSING manifest counts as auth-required (the platform default),
	// which closes the async-registration window where the app could mount
	// before its manifest said otherwise. A latched failure falls through:
	// the recovery dialog owns that screen, over the signed-out app.
	const needsIdentity =
		!identity &&
		!ConnectionManager.getInstance().getConnectionStatus().lastFailure &&
		activeManifest?.authenticated !== false &&
		activeAppId !== defaultAppId;
	if (needsIdentity) {
		// Signed out, the manifest may be GONE (anonymous manifests omit
		// auth-required apps) — fall back to the identity the tab remembered.
		const remembered = activeAppId === tabSession().appId ? tabSession() : undefined;
		if (!signedOutSurfaceHeld()) return <LoadingScreen iconUrl={activeManifest?.icon ?? remembered?.appIcon} />;
		return (
			<>
				{/* This screen returns before the shell chrome below mounts, yet
				    the shell's cookieless telemetry already captures on it — so
				    the visitor is asked here too, and a "Privacy settings"
				    request (openConsentBanner) reopens the banner for a
				    withdrawal. The host renders nothing with no key or when the
				    embedding host owns the switch. Under a privacy signal it
				    mounts only when Privacy settings asks for it. */}
				<ConsentBannerHost signedOut />
				<SignedOutScreen
					appName={activeManifest?.name ?? remembered?.appName ?? activeAppId}
					iconUrl={activeManifest?.icon ?? remembered?.appIcon}
					// Framed shells sign in through a separate window (the popup
					// flow) — say so; the loginRequest handler kicks it directly
					// off this button's gesture, no second prompt.
					note={isFramedShell() ? 'Sign in opens in a separate window; this preview continues automatically afterwards.' : undefined}
					onSignIn={() => ConnectionManager.getInstance().emit('shell:loginRequest', { appId: activeAppId })}
				/>
			</>
		);
	}

	if (hasFirstContent) firstContentRef.current = true;
	if (!firstContentRef.current) {
		// A latched failure (server unreachable, session expired) can strand the
		// boot on this rocket forever — no app content will ever arrive to flip
		// the latch. Surface the recovery banner OVER the rocket so the user
		// gets the Retry / Sign in path instead of an indefinite spinner.
		return (
			<>
				<ConnectionErrorBanner />
				<LoadingScreen />
			</>
		);
	}

	// --- Derived layout info -------------------------------------------------
	// The sidebar is always mounted (inside HostChromeProvider) and self-hides
	// when it has no content — i.e. when the app's AppLayout declares no
	// sidebar, the client area spans full width.
	const appName = activeApp?.branding?.appName ?? config.apps[0]?.name ?? 'RocketRide';
	// Only consider the status bar once the app has actually loaded. During the app-load gap
	// the client area shows the boot rocket (LoadingScreen); rendering the StatusBar there made
	// it blink in and then get covered by home-ui's AuthTransitionPage overlay — a one-frame
	// "flash" between the otherwise-identical loading/transition screens. Whether the bar
	// actually renders is the app's declaration (AppLayout showStatus/status), read by
	// StatusBarWithChrome from the chrome slot.
	const considerStatusBar = hasAppUi;
	// Whether an app loads from an App Builder dev build (a dev-overlay entry
	// or an injected dev remote): its load failures point at the build, not
	// at the server's copy.
	const isDevBuild = (appId: string): boolean => {
		const manifest = appManifest.find((m) => m.id === appId);
		return !!manifest && (manifest.dev === true || isDevRemote(manifest.moduleId));
	};

	// --- Render --------------------------------------------------------------
	return (
		<PrefsProvider value={prefsApi}>
		<ShellApiConfigProvider config={mergedApiConfig}>
		<HostChromeProvider>
		<OverlayManager>
		<CompactNavProvider value={compactNav}>
		<div style={styles.shell}>
			<ConnectionErrorBanner />
			{/* The frame's toast host, for every app (the home app's Catalog page has no Desktop and so no host of
			    its own). Mounted before the app, it is the one that draws; a Desktop's own host renders nothing. */}
			<ToastHost />
			{/* The consent banner, shell-owned: renders nothing with no key (no
			    probe key) or when the embedding host owns the switch (VS Code,
			    where the editor's telemetry setting governs), and waits for the
			    page to settle. Under a privacy signal it mounts only when
			    Privacy settings asks for it. The footer's "Privacy
			    settings" link reopens it on any surface, signed in too. */}
			<ConsentBannerHost signedOut={identity === null} />
			{/* The way to the navigation once it is a drawer. Renders nothing for
			    an app that has no sidebar to open. */}
			{isCompact && <CompactChromeBar open={drawerOpen} onOpen={() => setDrawerOpen(true)} />}

			{/* Main row: Sidebar | Client Area | Debug Panel */}
			<div style={styles.main}>
				{/* Sidebar zone — always mounted; self-hides when it has no content. */}
				<SidebarWithOverlay
					themeConfig={config.themeConfig}
					account={config.account}
					hideAppSwitcher={hideAppSwitcher}
					isSaas={(config.capabilities ?? []).includes('saas')}
					// Platform sidebar extras (ticker + docs) are HOST content;
					// a deep-app tab is the app's surface, so the slot is
					// withheld there along with Home/Switch App.
					sidebarExtras={hideAppSwitcher ? undefined : config.sidebarExtras}
				/>

				{/* Client area */}
				<div style={styles.overlayContainer}>
					<div style={styles.clientArea}>
						{hasAppUi && activeApp ? (
							// The framing control mounts the descriptor's `app`
							// component raw; the app declares its layout inside.
							// The reporter is bound to the DESCRIPTOR via appReporter
							// (a first-party telemetryId alias, else its id), so a late
							// event from a backgrounded app stamps its true emitter.
							// The app scope is keyed by the id the app was LOADED under
							// (its registry name for a deployed app): the descriptor
							// carries only the slug. Inside it the shell client stamps
							// that id on the app's spec runs, and the id and the
							// registry version its LOADED descriptor came from on a
							// run of the app's own pipe by reference (appClient.tsx):
							// not the manifest entry's, which an override of an
							// unloaded app or a refused repoint can move ahead of
							// the code running. None (a local or dev build) stamps
							// none, and the client refuses such a call.
							<AppErrorBoundary key={activeAppId} appName={appName}>
								<TelemetryProvider reporter={appReporter(activeAppId, activeApp, registeredAppIds)}>
									<AppClientScope appId={activeAppId} version={loadedRegistryVersion(activeAppId)}>
										<AppFrame
											app={activeApp}
											isConnected={isConnected}
											identity={identity}
										/>
									</AppClientScope>
								</TelemetryProvider>
							</AppErrorBoundary>
					) : devPending ? (
							// DEV PREVIEW, registration not yet injected: the dev
							// server may still be starting — showing an error here
							// is a lie that flashes and self-corrects (the injection
							// invalidates + retries the load when it lands). Hold
							// the loading animation instead, until the hold expires.
							<LoadingScreen iconUrl={activeManifest?.icon} />
						) : appLoadErrors[activeAppId] && !autoReloading ? (
							<div style={styles.appLoadError}>
								<div style={styles.appLoadErrorTitle}>Could not load {activeManifest?.name ?? activeAppId}</div>
								{/* Plain-language explanation; raw error lives behind Show Details */}
								<div style={styles.appLoadErrorMessage} role="alert">
									{friendlyLoadError(appLoadErrors[activeAppId], activeManifest?.name ?? activeAppId, isDevBuild(activeAppId))}
								</div>
								<div style={styles.appLoadErrorActions}>
									{/* Home is the guaranteed exit — $HOME resolves to the platform default */}
									<button type="button" style={styles.appLoadErrorButton} onClick={() => ConnectionManager.getInstance().emit('shell:switchApp', { appId: '$HOME' })}>
										Go to Home
									</button>
									<button type="button" style={styles.appLoadErrorButtonSecondary} onClick={() => retryApp(activeAppId)}>
										Try Again
									</button>
									<button type="button" style={styles.appLoadErrorButtonSecondary} onClick={() => setShowErrorDetails((v) => !v)}>
										{showErrorDetails ? 'Hide Details' : 'Show Details'}
									</button>
								</div>
								{/* Raw loader error, verbatim — for debugging (user-requested) */}
								{showErrorDetails && (
									<pre style={styles.appLoadErrorDetails}>{appLoadErrors[activeAppId]}</pre>
								)}
							</div>
						) : activeAppUnresolvable ? (
							// The active app id resolves to nothing on this server: the
							// manifest is settled (loaded, non-empty, or the watchdog gave
							// up) and has no entry for it — a stale per-tab session id from
							// a different shell flavour, a renamed/removed app, or (empty
							// manifest) an app this deployment simply does not have, e.g.
							// the SaaS home app on a server built without it. Say so with
							// an exit; never strand the user on the splash (loadDescriptor
							// returns false silently for unknown ids).
							<div style={styles.appLoadError}>
								<div style={styles.appLoadErrorTitle}>
									{activeAppId === defaultAppId ? 'Home app unavailable' : (unbuiltText?.title ?? 'App not found')}
								</div>
								<div style={styles.appLoadErrorMessage} role="alert">
									{activeAppId === defaultAppId
										? `This server has no home app (“${activeAppId}”) installed. It may not have been built and registered on this deployment.`
										: devLockedApp
											? `No dev build of “${activeAppId}” arrived from App Builder, and this server has no published app with that id. Check that the id matches appManifest.id in the app's package.json, and look for build errors in App Builder's Console pane.`
											: (unbuiltText?.message ?? `This server has no app with the id “${activeAppId}”. It may have been renamed, removed, or belong to a different RocketRide deployment.`)}
								</div>
								<div style={styles.appLoadErrorActions}>
									{activeAppId === defaultAppId ? (
										// "Go to Home" would loop straight back here. retryApp
										// can't help either: this branch requires NO manifest
										// entry, so loadDescriptor returns false immediately and
										// nothing changes. Reload the page instead so a refreshed
										// manifest (with the home app) can arrive.
										<button type="button" style={styles.appLoadErrorButton} onClick={() => window.location.reload()}>
											Try Again
										</button>
									) : (
										// Home is the guaranteed exit — $HOME resolves to the platform default
										<button type="button" style={styles.appLoadErrorButton} onClick={() => ConnectionManager.getInstance().emit('shell:switchApp', { appId: '$HOME' })}>
											Go to Home
										</button>
									)}
								</div>
							</div>
						) : appLoading || !activeApp ? (
							// Same bobbing rocket as the boot LoadingScreen and home-ui's
							// AuthTransitionPage (all phase-anchored) so the post-login
							// boot → app-load → transition handoff is one continuous animation
							// with no "Loading…" text frame flashing between them.
							<LoadingScreen iconUrl={activeManifest?.icon} />
						) : null}
					</div>

					{/* Faint brand mark for chrome-less (no sidebar, no status bar) apps;
					    gated on a mounted app UI so it never overlays boot/loading/error
					    surfaces. */}
					{hasAppUi && <FullScreenWatermark />}
				</div>

				{/* Load-failure modal — a switch-to-app failed while the current app
				    stayed on screen; shown over it instead of a page takeover. */}
				{loadFailure && !autoReloading && (
					/* Backdrop is inert like every shell dialog (OverlayManager is the
					   source of truth for the no-backdrop-dismiss rule); the footer
					   Close button is the dismiss control. */
					<div style={styles.loadFailureBackdrop}>
						<div style={styles.loadFailureDialog} role="dialog" aria-modal="true">
							<div style={styles.appLoadErrorTitle}>Could not load {loadFailure.name}</div>
							{/* Plain-language explanation; raw error behind Show Details */}
							<div style={styles.appLoadErrorMessage} role="alert">
								{friendlyLoadError(appLoadErrors[loadFailure.appId] ?? '', loadFailure.name, isDevBuild(loadFailure.appId))}
							</div>
							<div style={styles.appLoadErrorActions}>
								<button type="button" style={styles.appLoadErrorButton} onClick={dismissLoadFailure}>
									Close
								</button>
								<button type="button" style={styles.appLoadErrorButtonSecondary} onClick={handleModalRetry}>
									Try Again
								</button>
								<button type="button" style={styles.appLoadErrorButtonSecondary} onClick={() => setShowModalDetails((v) => !v)}>
									{showModalDetails ? 'Hide Details' : 'Show Details'}
								</button>
							</div>
							{/* Raw loader error, verbatim — for debugging */}
							{showModalDetails && (
								<pre style={styles.appLoadErrorDetails}>{appLoadErrors[loadFailure.appId]}</pre>
							)}
						</div>
					</div>
				)}

				{/* Debug panel (ALT+D) */}
				{debugOpen && (
					<DebugPanel onClose={() => setDebugOpen(false)} />
				)}
			</div>

			{/* Status bar — presence is the app's AppLayout declaration */}
			{considerStatusBar && (
				<StatusBarWithChrome
					appName={appName}
					isConnected={isConnected}
					isAuthenticated={identity !== null}
					statusMessage={statusMessage}
					onToggleBottomPanel={() => {}}
				/>
			)}
		</div>
		</CompactNavProvider>
		</OverlayManager>
		</HostChromeProvider>
		</ShellApiConfigProvider>
		</PrefsProvider>
	);
};

// =============================================================================
// SIDEBAR WRAPPER — connects Sidebar to OverlayManager context
// =============================================================================

/**
 * Thin wrapper that connects the sidebar frame to the OverlayManager context
 * so it can trigger Account/Settings overlays — and picks WHICH frame renders.
 *
 * Frame resolution: the rail-plus-panel frame exists ONLY for apps that
 * declare view containers (`sidebarViews`) — one rail icon per container.
 * A classic `sidebar={content}` declaration (or the presence-only legacy
 * descriptor) always renders the classic column; it is never projected
 * into the rail as a synthetic single icon. On top of that, the classic
 * column also wins when:
 *   • compact width — every mode shares the classic drawer below the
 *     breakpoint (a rail-plus-panel makes no sense on a phone), and
 *   • an effective 'rocketride' mode — the user's General > Sidebar setting
 *     when it is anything but 'default' (it overrides the app), otherwise the
 *     app's explicit `sidebarMode` opt-out (kept for migration).
 * Apps with no sidebar declaration render no frame (both frames self-hide).
 */
const SidebarWithOverlay: React.FC<{
	themeConfig: ShellConfig['themeConfig'];
	account: ShellConfig['account'];
	hideAppSwitcher?: boolean;
	/** Server-probed edition flag ('saas' capability) — gates SaaS-only menu items. */
	isSaas?: boolean;
	/** Host-owned sidebar extras (already withheld for deep-app tabs). */
	sidebarExtras?: ShellConfig['sidebarExtras'];
}> = ({ themeConfig, account, hideAppSwitcher, isSaas, sidebarExtras }) => {
	const onOverlay = useOverlay();
	const { sidebarMode, sidebarViews } = useHostChromeState();
	const { isCompact } = useCompactNav();
	const { activeAppId, settings } = useWorkspace();

	// The user's General > Sidebar setting: 'default' (or unset) defers to the
	// app's declared mode; any concrete choice overrides what the app requested.
	const settingMode = settings['rocketride.general.sidebar'];
	const userMode: ShellSidebarMode | null = settingMode === 'vscode' || settingMode === 'cursor' || settingMode === 'rocketride' ? settingMode : null;
	const effectiveMode: ShellSidebarMode | null = userMode ?? sidebarMode;

	// Only DECLARED view containers earn the workbench frame — a classic
	// `sidebar={content}` node (or the presence-only legacy descriptor) is
	// built for the classic column and renders there, whatever mode is asked.
	const hasDeclaredViews = (sidebarViews?.length ?? 0) > 0;
	const optedOut = effectiveMode === 'rocketride';
	if (hasDeclaredViews && !optedOut && !isCompact) {
		return (
			<SidebarWorkbench
				key={activeAppId}
				variant={effectiveMode === 'cursor' ? 'cursor' : 'vscode'}
				themeConfig={themeConfig}
				account={account}
				hideAppSwitcher={hideAppSwitcher}
				isSaas={isSaas}
				onOverlay={onOverlay}
				sidebarExtras={sidebarExtras}
			/>
		);
	}
	return (
		<Sidebar
			themeConfig={themeConfig}
			account={account}
			hideAppSwitcher={hideAppSwitcher}
			isSaas={isSaas}
			onOverlay={onOverlay}
			sidebarExtras={sidebarExtras}
		/>
	);
};

// =============================================================================
// FULL-SCREEN WATERMARK — faint brand mark for chrome-less apps
// =============================================================================

/**
 * Faint RocketRide wordmark overlaid on the client area's lower-left corner.
 *
 * Presence mirrors the chrome's self-hide rules, inverted: an app whose
 * AppLayout declares neither a sidebar nor a status bar registers nothing in
 * the host-chrome slots, the standard chrome (and the wordmark in its header)
 * is absent, and the app spans the full client area — so the brand mark
 * surfaces here instead. Any registered chrome zone (sidebar OR status bar)
 * already anchors the shell's identity on screen, so the watermark withdraws.
 * Must render inside HostChromeProvider.
 *
 * Purely decorative: pointer events pass through and it is hidden from the
 * accessibility tree.
 */
const FullScreenWatermark: React.FC = () => {
	const { sidebarContent, statusBarContent, hideWatermark } = useHostChromeState();
	// Any registered chrome zone means shell branding is on screen — no mark.
	// A host that draws its own frame asks for none either (useHideWatermark).
	if (hideWatermark || sidebarContent != null || statusBarContent != null) return null;
	return (
		<div style={styles.fullScreenWatermark} aria-hidden="true">
			{/* currentColor fills from the wrapper's --rr-text-primary */}
			<RocketRideWordmark height={15} color="currentColor" />
		</div>
	);
};

// =============================================================================
// STATUS BAR WRAPPER — connects StatusBar to the host-chrome app slot
// =============================================================================

/**
 * Thin wrapper that reads the app-declared status-bar content from the
 * host-chrome state (it must render INSIDE HostChromeProvider, which
 * ShellLayout itself mounts) and decides the bar's presence: the bar exists
 * exactly when the app declared it (AppLayout `showStatus`/`status`, which
 * registers a non-null node in the slot).
 */
const StatusBarWithChrome: React.FC<{
	appName: string;
	isConnected: boolean;
	isAuthenticated: boolean;
	statusMessage: string | null;
	onToggleBottomPanel: () => void;
}> = (props) => {
	const { statusBarContent, statusBarCenter } = useHostChromeState();
	// Presence rule: the app declared a status bar, or there is no bar.
	if (statusBarContent == null) return null;
	return <StatusBar {...props} appContent={statusBarContent} centerContent={statusBarCenter} />;
};
// COMPACT CHROME BAR — the only way to the navigation below the breakpoint
// =============================================================================

/**
 * A 44px bar with a hamburger, shown only while the sidebar is a drawer.
 *
 * Above `styles.main` rather than floating over the client area: eleven apps
 * draw their own top-left content — grids, canvases, chat headers — and a
 * floating button would sit on top of some of them. A bar costs every app 44px
 * below the breakpoint and is the only placement that cannot occlude anything.
 *
 * Defined here, inside `HostChromeProvider`, so it can ask the same question
 * the sidebar asks: an app with no sidebar gets no bar and no hamburger, and is
 * byte-for-byte unchanged at every width.
 *
 * @param props.open - Whether the drawer is currently showing.
 * @param props.onOpen - Asks for the drawer.
 * @returns The bar, or nothing when this app has no navigation.
 */
const CompactChromeBar: React.FC<{ open: boolean; onOpen: () => void }> = ({ open, onOpen }) => {
	const hasSidebar = useHasSidebarContent();
	const { activeAppId, loadedApps, appManifest } = useWorkspace();
	if (!hasSidebar) return null;

	// The app's own branding first, its manifest entry second — the same order
	// the client area uses for the error boundary's label.
	const title =
		loadedApps[activeAppId]?.branding?.appName
		?? appManifest.find((entry) => entry.id === activeAppId)?.name
		?? '';

	return (
		<div
			style={{
				display: 'flex', alignItems: 'center', gap: 8,
				height: 44, flexShrink: 0, padding: '0 4px',
				background: 'var(--rr-bg-paper)',
				borderBottom: '1px solid var(--rr-border)',
			}}
		>
			<button
				type="button"
				aria-label="Open navigation"
				aria-expanded={open}
				aria-controls="rr-shell-sidebar"
				onClick={onOpen}
				style={{
					display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
					width: 44, height: 44, padding: 0,
					border: 'none', background: 'transparent', cursor: 'pointer',
					color: 'var(--rr-text-primary)',
				}}
			>
				<BxMenu size={22} />
			</button>
			<span style={{ fontSize: 15, fontWeight: 600, color: 'var(--rr-text-primary)', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
				{title}
			</span>
		</div>
	);
};
