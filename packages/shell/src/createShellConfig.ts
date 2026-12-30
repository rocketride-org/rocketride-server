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
// createShellConfig — Assembles the ShellConfig for the cloud host
// =============================================================================

import React from 'react';
import { fetchAndApplyTheme } from './themes';
import type { ShellConfig, ShellApiConfig, AppManifestEntry } from './components/workspace/types';
import { ConnectionManager } from './connection/connection';
import { SidebarFooterExtras, openPlatformDocs } from './components/sidebar-footer/SidebarFooter';

// =============================================================================
// API CONFIG — read from RR_* process.env defines (cloud only)
// =============================================================================

/**
 * Compile-time snapshot of the RR_* environment variables baked into the cloud
 * bundle by rsbuild's `source.define` substitution.
 *
 * This object is passed into ShellConfig and distributed to remote apps through
 * React context (ShellApiConfigProvider / useShellApiConfig).  Remote apps must
 * NEVER read `process.env` directly — they must use `useShellApiConfig()`.
 *
 * NOTE: RR_STRIPE_PUBLISHABLE_KEY is deliberately NOT baked here — it is
 * environment-specific (pk_test vs pk_live) and arrives at runtime from the
 * server probe (see buildShellConfig), keeping the built bundle promotable
 * between environments byte-for-byte.
 */
const API_CONFIG: ShellApiConfig = {
	// The server address and API keys are DELIBERATELY absent: the shell
	// self-targets from window.location.origin, and keys enter through the
	// ApiKeyLogin prompt — never through the bundle. (The contract fields
	// remain declared; they are simply never populated.)
	// Zitadel OIDC issuer URL — required for the OAuth2 PKCE sign-in flow
	RR_ZITADEL_URL:            process.env.RR_ZITADEL_URL,
	// OAuth2 client ID registered with Zitadel for this SPA
	RR_ZITADEL_CLIENT_ID:      process.env.RR_ZITADEL_CLIENT_ID,
	// Ids of the external identity providers linked to the login policy; a
	// sign-in that names one goes straight to it. Unset = the IdP's own page.
	RR_ZITADEL_IDP_GOOGLE:     process.env.RR_ZITADEL_IDP_GOOGLE,
	RR_ZITADEL_IDP_MICROSOFT:  process.env.RR_ZITADEL_IDP_MICROSOFT,
};

// =============================================================================
// THEME OPTIONS
// =============================================================================

/**
 * Ordered list of theme choices surfaced in the Shell's theme picker.
 *
 * Each entry maps a CSS theme bundle identifier (`id`) to a human-readable
 * display name (`name`).  The first entry (`rocketride-light`) is applied
 * as the default theme via `onInit`.
 */
const THEME_OPTIONS = [
	{ id: 'rocketride-light', name: 'RocketRide Light' },
	{ id: 'light', name: 'Light' },
	{ id: 'dark', name: 'Dark' },
	{ id: 'gray', name: 'Gray' },
	{ id: 'rocketride', name: 'RocketRide Dark' },
];

// =============================================================================
// BUILD SHELL CONFIG
// =============================================================================

/**
 * Assembles and returns the complete `ShellConfig` for the cloud host.
 *
 * Called once during app bootstrap after the server has delivered the app
 * manifest JSON.  All apps (including home) come from the manifest — there
 * are no built-in apps prepended.
 *
 * @param apps                 - Array of app manifest entries from the server probe.
 * @param capabilities         - Server capability tags (['oss'] or ['saas']).
 * @param stripePublishableKey - Stripe publishable key from the server probe;
 *                               empty when the server has no billing configured.
 * @param serverUri            - The probe's resolved endpoints.api — where live
 *                               traffic connects. Empty = window.location.origin.
 * @param telemetry            - PostHog config from the server probe; empty key =
 *                               telemetry off (OSS, or no key configured).
 * @returns A fully populated ShellConfig ready to pass to `<ShellApp>`.
 */
export function buildShellConfig(apps: AppManifestEntry[], capabilities: string[] = [], stripePublishableKey = '', serverUri = '', telemetry: { key?: string; host?: string } = {}): ShellConfig {
	// Determine mode from server capabilities
	const isSaas = capabilities.includes('saas');
	const brandName = isSaas ? 'RocketRide Cloud' : 'RocketRide';

	return {
		// All apps from the server probe — no built-in apps
		apps,

		// Server capabilities for feature-flagging (billing, OAuth, etc.)
		capabilities,

		// Where live traffic connects (the probe's resolved endpoints.api) —
		// empty falls through to window.location.origin in the connection.
		serverUri,

		// Build-time API endpoints plus the server-supplied Stripe key —
		// runtime-sourced so the bundle stays environment-neutral
		apiConfig: { ...API_CONFIG, RR_STRIPE_PUBLISHABLE_KEY: stripePublishableKey || undefined, RR_POSTHOG_KEY: telemetry.key || undefined, RR_POSTHOG_HOST: telemetry.host || undefined },

		// Branding shown on the loading screen before any app is mounted
		loginBranding: {
			appName: brandName,
			welcomeTitle: brandName,
			welcomeSubtitle: 'Select an app to get started.',
		},

		// Apply the user's saved theme on first mount so the loading screen
		// background matches their preference instead of always showing light.
		// PRECEDENCE: the saved theme ID (rr:theme — the user's actual pick,
		// rewritten by every setTheme including home-ui's toggle) wins; the
		// home appearance MODE (rr:home:theme, 'light'/'dark' only) is a
		// fallback hint for browsers that have never saved an id. Preferring
		// the mode mapped boots to rocketride[-light] while the restore path
		// applied the saved id — two palettes alternating between boots.
		// Unknown ids never apply (a 404'd theme would render tokenless).
		onInit: () => {
			const saved = (() => {
				try {
					const id = localStorage.getItem('rr:theme');
					if (id && THEME_OPTIONS.some((option) => option.id === id)) return id;
				} catch { /* unreadable storage — fall through to the hint */ }
				const homeTheme = (() => { try { return localStorage.getItem('rr:home:theme'); } catch { return null; } })();
				if (homeTheme === 'dark') return 'rocketride';
				return 'rocketride-light';
			})();
			return fetchAndApplyTheme(saved, '/shell/themes').catch(console.error);
		},

		// The CLOUD host's sidebar extras: the platform's announcements
		// ticker + Documentation row. Host-owned by design — the shell's
		// sidebar renders only what this provides, and deep-app tabs get
		// nothing (ShellLayout withholds the slot there).
		sidebarExtras: {
			render: (opts?: { padded?: boolean }) => React.createElement(SidebarFooterExtras, { onOpenDocs: openPlatformDocs, padded: opts?.padded }),
			onOpenDocs: openPlatformDocs,
		},

		themeConfig: {
			options: THEME_OPTIONS,

			// Fetch and apply the selected theme's CSS tokens, then broadcast
			// the resolved token map so remote app iframes can synchronise
			onThemeChange: (themeId: string) => {
				fetchAndApplyTheme(themeId, '/shell/themes')
					.then((tokens) => ConnectionManager.getInstance().emit('shell:themeChange', { tokens }))
					.catch(console.error);
			},
		},

		// Account info populated by ShellApp after auth
		account: {},
	};
}
