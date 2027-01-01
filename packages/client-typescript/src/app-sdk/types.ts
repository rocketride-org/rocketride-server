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
// APP SDK TYPES
// =============================================================================
//
// Type definitions for the RocketRide shell app plugin system.
//
// These mirror shell/src/workspace/types.ts so that third-party apps can
// import them from `rocketride/app-sdk` without depending on the shell
// monorepo package.  At runtime, Module Federation replaces stub implementations
// with the real singletons from the shell host.
// =============================================================================

import type * as React from 'react';
import type { SignupProperties } from '../client/types/signup';

// =============================================================================
// SHELL COMPONENT PROP CONTRACTS
// =============================================================================

/**
 * Props injected by the shell into the app's main `<App />` component.
 *
 * The shell passes connection and identity state so the app can react to
 * auth and connectivity changes without subscribing to the event bus.
 */
export interface ShellAppProps {
	/** Whether the RocketRide WebSocket is currently connected. */
	isConnected: boolean;
	/** Authenticated user identity, or null when not logged in. */
	identity: ConnectResult | null;
}

/**
 * Authenticated user identity returned by the RocketRide server after
 * a successful connection.  Includes profile, org, and subscription info.
 */
export interface ConnectResult {
	/** User token for subsequent requests. */
	userToken?: string;
	/** User's display name. */
	displayName?: string;
	/** User's email address. */
	email?: string;
	/** User's unique ID. */
	userId?: string;
	/** Organizations the user belongs to. */
	organizations?: { id: string; name: string }[];
	/** Apps on the user's desktop — full manifest entries with appStatus + onDesktop. */
	apps?: { id: string; moduleId: string; name: string; entry?: string; registryVersion?: number; appStatus?: string; onDesktop?: boolean; [key: string]: unknown }[];
	/** Open-ended additional fields. */
	[key: string]: unknown;
}

// =============================================================================
// WORKSPACE PREFERENCES
// =============================================================================

/**
 * Persisted preferences for a single app instance.
 *
 * Some fields (theme, sidePanelOpen) are mirrored to global.json so they
 * survive app switches.  The index signature allows apps to stash
 * additional preference keys.
 */
export interface WorkspacePrefs {
	/** ID of the currently active view or panel within the app. */
	activeView: string;
	/** ID of the currently active sidebar activity. */
	activeActivity: string | null;
	/** Whether the sidebar zone is expanded. */
	sidePanelOpen: boolean;
	/** Current theme ID. */
	theme: string;
	/** Extensible — apps can store additional preference keys. */
	[key: string]: unknown;
}

// =============================================================================
// SETTING SCHEMA — VSCode contributes.configuration compatible
// =============================================================================

/** Value types a setting may hold — mirrors the JSON primitive types. */
export type SettingValue = string | number | boolean;

/**
 * JSON-Schema-style declaration of a single setting.
 *
 * The shape is 100% format-compatible with a property entry in the VSCode
 * extension specification's `contributes.configuration` section.  RocketRide
 * editor extensions use the JSON-Schema `format` keyword
 * ('rocketride.envkey', 'rocketride.service').
 *
 * Display labels DERIVE from the setting key, VSCode-style — there is no
 * label field ('pipelineTraceLevel' renders as "Pipeline Trace Level").
 */
export interface SettingSchema {
	/** JSON type of the value. Drives the rendered control. */
	type: 'string' | 'number' | 'integer' | 'boolean';
	/** Default value when the user has not set this key (schema-only; never stored). */
	default?: SettingValue;
	/** Plain-text description shown below the setting label. */
	description?: string;
	/** Markdown variant of the description. */
	markdownDescription?: string;
	/** Fixed value choices — renders as a dropdown. */
	enum?: Array<string | number>;
	/** Per-choice descriptions aligned with `enum`. */
	enumDescriptions?: string[];
	/** Ordering hint within the section (lower renders first). */
	order?: number;
	/** RocketRide editor extension: 'rocketride.envkey' | 'rocketride.service'. */
	format?: string;
	/** Service classType filter — only used with format 'rocketride.service'. */
	classType?: string;
	/** Extension keyword: highlight the setting as required when unset. */
	required?: boolean;
	/** Extension keyword: placeholder text for empty string inputs. */
	placeholder?: string;
}

/**
 * An app's settings contribution — the exact `contributes.configuration`
 * shape from the VSCode extension manifest specification.
 *
 * Declared in the app's `package.json` under
 * `appManifest.contributes.configuration`.  Keys are dotted and prefixed
 * with the app id (e.g. 'rocketride.pipeBuilder.pipelineTraceLevel').
 */
export interface AppConfiguration {
	/** Section title shown in the settings page nav (defaults to the app name). */
	title?: string;
	/** Setting declarations keyed by full dotted setting key. */
	properties: Record<string, SettingSchema>;
}

// =============================================================================
// APP MANIFEST ENTRY
// =============================================================================

/**
 * Lightweight descriptor for an app, available at boot before the app's
 * JavaScript bundle has been loaded.
 *
 * Generated at build time from each app's `package.json` `appManifest` field.
 */
export interface AppManifestEntry {
	/** Stable unique identifier (e.g. 'rocketride.myApp'). */
	id: string;
	/** Module Federation container name (derived from id). */
	moduleId: string;
	/** The publisher's developer id, derived by the server from the id's namespace. */
	publisher?: string;
	/** The publishing organization's display name, shown in the app store; absent when unknown (show `publisher` then). */
	publisherName?: string;
	/** Display name shown in the app switcher. */
	name: string;
	/** Short description shown in the app store. */
	description?: string;
	/** URL to the app's icon. */
	icon?: string;
	/** Markdown description for the app detail page. */
	readme?: string;
	/** Categories for filtering/grouping in the app store. */
	categories?: string[];
	/** The app's settings contribution (VSCode contributes.configuration shape). */
	configuration?: AppConfiguration;
	/**
	 * Resolved app version (semver) for the desktop tile version chip —
	 * a built-in's package version, a marketplace app's active version, or
	 * a deployed pin's appVersion. Absent when the server sent none.
	 */
	version?: string;
	/** Registry version number the entry resolves to (the scope-walk winner). */
	registryVersion?: number;
	/** True on a local dev app the shell registers itself (a live watch build); the server never sends it. */
	dev?: boolean;
	/** When false, the app runs without authentication. Default: true. */
	authenticated?: boolean;
	/** When false, the status bar is hidden for this app. Default: true. */
	statusBar?: boolean;
	/** Async loader — dynamically imports and returns the full AppDescriptor. */
	load: () => Promise<AppDescriptor>;
}

// =============================================================================
// APP DESCRIPTOR
// =============================================================================

/**
 * Branding tokens for a specific app shown in the shell.
 */
export interface ShellBrandingConfig {
	/** App display name used in the sidebar header. */
	appName: string;
	/** Logo rendered in the expanded sidebar header. */
	logo?: React.ReactNode;
	/** Compact logo rendered in the collapsed sidebar header. */
	logoCollapsed?: React.ReactNode;
	/** Whether to keep the announcements ticker out of this app's sidebar. */
	hideAnnouncements?: boolean;
	/**
	 * Theme-aware icon for the sidebar header.
	 * The shell picks iconDark on dark palettes, iconLight on light palettes.
	 * Falls back to the manifest `icon` SVG, then to a 2-letter monogram.
	 */
	iconDark?: React.ReactNode;
	/** Light-palette variant of the sidebar header icon. */
	iconLight?: React.ReactNode;
	/** Single icon used when iconDark/iconLight are not provided. */
	icon?: React.ReactNode;
	/** Logo rendered on the welcome/loading screen. */
	welcomeLogo?: React.ReactNode;
	/** Title text on the welcome/loading screen. */
	welcomeTitle?: string;
	/** Subtitle text on the welcome/loading screen. */
	welcomeSubtitle?: string;
}

/** Unsubscribe handle for a dev-tool channel subscription. */
export type ToolChannelUnsubscribe = () => void;

/** Per-call options for a dev-tool channel op call. */
export interface IToolCallOptions {
	/** Timeout override in milliseconds. */
	timeoutMs?: number;
}

/**
 * The typed channel between a dev tool's controller (`devToolSidebar`) and its
 * document views (`devToolFrame` mounts).
 */
export interface ToolChannel {
	/** Controller only: publish a retained state snapshot for a topic. */
	publishState(topic: string, snapshot: unknown): void;
	/** Subscribe to a state topic (replays retained snapshot synchronously if present). */
	onState(topic: string, cb: (snapshot: unknown) => void): ToolChannelUnsubscribe;
	/** Send a fire-and-forget event to the other side. */
	sendEvent(name: string, payload?: unknown): void;
	/** Subscribe to an event by name. */
	onEvent(name: string, cb: (payload: unknown) => void): ToolChannelUnsubscribe;
	/** Frame side: invoke a controller op and await its result. */
	call(op: string, args?: unknown, opts?: IToolCallOptions): Promise<unknown>;
	/** Controller side: serve an op by name. */
	serveOp(op: string, handler: (params: unknown) => unknown): ToolChannelUnsubscribe;
}

/**
 * Props every dev-tool component (`devToolFrame` / `devToolSidebar`) receives from its host workbench.
 */
export interface DevToolProps {
	/** Channel connecting this tool's frame and sidebar mounts. */
	channel: ToolChannel;
	/** Multi-document host controls (present on hosts supporting multiple tool tabs). */
	documents?: {
		/** Opens (or focuses) the tool document for one key. */
		open(docKey: string, title: string): void;
		/** Closes the tool document for one key. */
		close(docKey: string): void;
	};
	/** Document key this frame mount serves, when opened via `documents.open`. */
	docKey?: string;
	/** Active document key fronted in the host editor area (sidebar mounts on multi-doc hosts). */
	activeDocKey?: string | null;
}

/**
 * Full descriptor contributed by each app plugin bundle.
 *
 * The shell stores one of these per app once the dynamic import triggered
 * by `AppManifestEntry.load()` resolves.
 */
export interface AppDescriptor {
	/** Unique stable identifier — must match the manifest id. */
	id: string;
	/** Display name shown in the app switcher. */
	name: string;
	/**
	 * The `app` value stamped on this app's telemetry events; defaults to
	 * `id`. Only honoured for first-party apps (`rocketride` or `rocketride.*`); for any other
	 * app the shell ignores it and uses `id`. Never `'shell'` or another
	 * app's id. Must match `^[A-Za-z0-9._-]{1,128}$`; any other value falls
	 * back to `id` without a warning.
	 */
	telemetryId?: string;
	/** Optional icon shown in the app switcher list. */
	icon?: React.ReactNode;
	/** Branding tokens (logo, welcome text) for the app. */
	branding: ShellBrandingConfig;
	/**
	 * The app's ONE mount point, rendered raw in the client area. The app
	 * composes its own layout inside with `<AppLayout>` (one column, sidebar,
	 * status bar — declared as props from the app's single tree).
	 */
	app: React.ComponentType<ShellAppProps>;
	/** How this app prefers the shell's sidebar to open (`'expanded' | 'collapsed'`). */
	sidebar?: 'expanded' | 'collapsed';
	/**
	 * Optional cross-app component catalog. Never mounted by the shell —
	 * entries are loadable by other apps via `useAppComponent()`.
	 */
	components?: {
		[key: string]: React.ComponentType<any> | undefined;
	};
	/** Dev-tool main surface mounted directly by a host workbench. */
	devToolFrame?: React.ComponentType<DevToolProps>;
	/** Dev-tool sidebar controller mounted in the host workbench sidebar. */
	devToolSidebar?: React.ComponentType<DevToolProps>;
}

// =============================================================================
// SHELL THEME CONFIG
// =============================================================================

/** A single theme option shown in the shell's theme picker. */
export interface ShellThemeOption {
	/** CSS theme bundle identifier (e.g. 'rocketride-light'). */
	id: string;
	/** Human-readable display name. */
	name: string;
}

/** Theme configuration supplied by the host app. */
export interface ShellThemeConfig {
	/** Ordered list of theme choices. */
	options: ShellThemeOption[];
	/** Called after the shell updates prefs.theme. */
	onThemeChange?: (themeId: string) => void;
}

// =============================================================================
// SHELL API CONFIG
// =============================================================================

/**
 * All runtime configuration — passed from the host through the shell
 * into every remote app via useShellApiConfig().
 *
 * Keys are RR_* format so they mirror the .env variable names exactly.
 * Remote apps never read process.env directly.
 */
export interface ShellApiConfig {
	/** Base URI for the RocketRide WebSocket server. */
	ROCKETRIDE_URI?: string;
	/** Hard-coded API key for dev; bypasses OAuth2 when present. */
	RR_APIKEY?: string;
	/** Stripe publishable key. */
	RR_STRIPE_PUBLISHABLE_KEY?: string;
	/** Zitadel instance base URL for PKCE OAuth login. */
	RR_ZITADEL_URL?: string;
	/** Zitadel application client ID. */
	RR_ZITADEL_CLIENT_ID?: string;
	/** Zitadel id of the Google identity provider; set = a sign-in can go straight to Google. */
	RR_ZITADEL_IDP_GOOGLE?: string;
	/** Zitadel id of the Microsoft identity provider; set = a sign-in can go straight to Microsoft. */
	RR_ZITADEL_IDP_MICROSOFT?: string;
	/** Additional runtime settings from .workspace/settings.json. */
	[key: string]: string | undefined;
}

// =============================================================================
// WORKSPACE CONTEXT
// =============================================================================

/**
 * Context object returned by useWorkspace().
 *
 * Provides access to workspace state, preferences, settings, the app
 * manifest, and the event bus.
 */
export interface IWorkspaceContext {
	/** True once the initial workspace load from disk has completed. */
	loaded: boolean;
	/** True while the active app's descriptor is being dynamically loaded. */
	appLoading: boolean;
	/** The active app's preferences. */
	prefs: WorkspacePrefs;
	/** Opaque app-owned state (used by Documents library). */
	appState: Record<string, unknown>;
	/** Update the opaque app-owned state via a functional updater. */
	updateAppState: (updater: (prev: Record<string, unknown>) => Record<string, unknown>) => void;
	/** ID of the currently active app. */
	activeAppId: string;
	/** Lightweight manifest entries for all apps. */
	appManifest: AppManifestEntry[];
	/** Fully loaded AppDescriptors, keyed by appId. */
	loadedApps: Record<string, AppDescriptor>;
	/**
	 * EFFECTIVE settings keyed by dotted setting key — every declared default
	 * overlaid with the user's stored overrides, so reading a setting is a
	 * plain lookup (no fallback needed at call sites).  Each value keeps its
	 * declared JSON type (string | number | boolean).
	 */
	settings: Record<string, SettingValue>;
	/**
	 * Persist a single setting value.  Writing a value equal to the schema
	 * default deletes the override (settings.json stores deltas only);
	 * undefined resets to default explicitly.
	 */
	updateSetting: (key: string, value: SettingValue | undefined) => void;
	/** Update the active app's workspace preferences. */
	updatePrefs: (patch: Partial<WorkspacePrefs>) => void;
	/** @deprecated Use `updatePrefs` for prefs, `connectionManager.emit('shell:switchApp')` for app switches. */
	dispatch: (action: { type: string; [key: string]: unknown }) => void;
	/** Emit a named event to all subscribers. */
	emit: (event: string, payload: any) => void;
	/** Subscribe to a named event. Returns an unsubscribe function. */
	on: (event: string, handler: (payload: any) => void) => () => void;
}


// =============================================================================
// VIRTUAL FILE SYSTEM
// =============================================================================

/**
 * Virtual file system interface — the single abstraction for all file I/O.
 *
 * Created by the hosting container and passed to both the Documents
 * singleton and the Explorer component.
 */
export interface IVirtualFileSystem {
	/** Lists the contents of a directory. */
	list(dir: string): Promise<{ name: string; type: 'file' | 'dir' }[]>;
	/** Reads file content. Returns any serializable value. */
	read(path: string): Promise<unknown>;
	/** Writes content to a file. */
	write(path: string, content: unknown): Promise<void>;
	/** Renames a file or directory. */
	rename(oldPath: string, newPath: string): Promise<void>;
	/** Deletes a file or directory. */
	delete(path: string): Promise<void>;
	/** Creates a directory. */
	mkdir(path: string): Promise<void>;
}

// =============================================================================
// DOCUMENTS MODEL
// =============================================================================

/** A single open document. One per URI. Content held in memory. */
export interface Document {
	/** Unique file path / identifier. */
	uri: string;
	/** In-memory content — any serializable value, stored and returned as-is. */
	content: unknown;
	/** True if the document has unsaved changes. */
	dirty: boolean;
	/** Monotonically increasing version counter. */
	version: number;
	/** Number of editors currently viewing this document. */
	editorCount: number;
	/** True if the document has never been saved to disk. */
	isNew: boolean;
}

/** An editor — a view onto a Document with independent viewport state. */
export interface Editor {
	/** Unique editor instance ID. */
	id: string;
	/** URI of the document this editor views. */
	documentUri: string;
	/** Scroll position (pixels from top). */
	scrollTop: number;
	/** Scroll position (pixels from left). */
	scrollLeft: number;
	/** Cursor line number (1-based). */
	cursorLine: number;
	/** Cursor column number (1-based). */
	cursorColumn: number;
	/** Display label for the tab. */
	label: string;
}

/** Split orientation for editor groups. */
export type SplitOrientation = 'horizontal' | 'vertical';

/** An editor group — a pane container holding ordered editors. */
export interface EditorGroup {
	/** Unique group ID. */
	id: string;
	/** Ordered list of editor IDs in this group. */
	editorIds: string[];
	/** Index of the currently active editor. */
	activeEditorIndex: number;
	/** Split orientation relative to sibling groups. */
	orientation: SplitOrientation;
	/** Relative size as a flex ratio. */
	size: number;
}

/** Complete documents model state. */
export interface DocumentsState {
	/** All open documents keyed by URI. */
	documents: Record<string, Document>;
	/** All editor instances keyed by editor ID. */
	editors: Record<string, Editor>;
	/** All editor groups keyed by group ID. */
	groups: Record<string, EditorGroup>;
	/** Ordered list of group IDs defining the layout order. */
	groupOrder: string[];
	/** ID of the currently focused group. */
	activeGroupId: string;
}

// =============================================================================
// SHELL EVENT MAP
// =============================================================================

/**
 * Typed map of all shell event names to their payload shapes.
 *
 * Augment via module declaration merging to add app-specific events:
 *
 * ```ts
 * declare module 'rocketride/app-sdk' {
 *   interface ShellEventMap {
 *     'myapp:dataUpdated': { recordId: string };
 *   }
 * }
 * ```
 */
/**
 * Plan payload for the `shell:subscribe` event. Mirrors the `AppPrice` row from
 * the `app_prices` table (see the client billing types) so the preselected-plan
 * checkout flow is type-checked end to end rather than passing an opaque value.
 */
export interface CheckoutPlan {
	/** Internal price UUID. */
	id: string;
	/** App identifier. */
	appId: string;
	/** Stripe price_* identifier. */
	stripePriceId: string;
	/** Human-readable tier label (e.g. "Starter", "Pro"). */
	nickname: string;
	/** Price in smallest currency unit (e.g. cents for USD). */
	amountCents: number;
	/** ISO 4217 currency code. */
	currency: string;
	/** Billing interval. */
	interval: 'month' | 'year' | 'one_time' | '';
	/** Full plan metadata (description, action, order, kind, credits, etc.). */
	metadata?: Record<string, unknown> | null;
	/** Whether the price is active. */
	isActive: boolean;
	/** ISO 8601 creation timestamp. */
	createdAt: string | null;
}

/**
 * A product-telemetry fact the shell observed (`auth:start`, `auth:complete`),
 * the payload of `shell:telemetry` and an item of `drainTelemetry()`. The shell
 * has no analytics transport: the active app forwards facts to its own.
 * Mirrors the shell's `TelemetryFact` (shell/src/util/telemetryChannel.ts).
 */
export interface TelemetryFact {
	/** Event name from the app's telemetry contract (e.g. 'auth:start'). */
	event: string;
	/** Flat properties of the fact. */
	props: Record<string, unknown>;
	/** Wall-clock milliseconds when the shell observed the fact: the forwarder's event time. */
	ts: number;
	/** Unique within the tab: the forwarder's once-per-fact key. */
	id: string;
}

// eslint-disable-next-line @typescript-eslint/no-empty-interface
export interface ShellEventMap {
	'shell:connected': Record<string, never>;
	'shell:disconnected': { reason: string; hasError: boolean };
	'shell:login': { user: ConnectResult };
	'shell:logout': Record<string, never>;
	/**
	 * `register` marks a sign-up intent ("Get Started"); `idp` goes straight to
	 * that identity provider; `createAccount` asks for the registration form
	 * instead of the login page; `auto` is set by the shell's own auth gate, so
	 * apps leave it unset.
	 */
	'shell:loginRequest': { appId?: string; register?: boolean; auto?: boolean; signupProperties?: SignupProperties; idp?: 'google' | 'microsoft'; createAccount?: boolean };
	/**
	 * A telemetry fact the shell observed. `auth:start` is never delivered
	 * here (the OAuth redirect follows at once): it is held, and handed over
	 * with the facts raised before the app subscribed by
	 * `connectionManager.drainTelemetry()`.
	 */
	'shell:telemetry': TelemetryFact;
	'shell:logoutRequest': Record<string, never>;
	/**
	 * Optional `params` are query parameters the app reads from its location
	 * at mount: the shell writes them into the URL before it mounts the app.
	 * Keys a previous switch wrote are dropped. An app already on screen is
	 * not remounted: the URL changes, the app does not.
	 */
	'shell:switchApp': { appId: string; params?: Record<string, string> };
	'shell:subscribe': { app: AppManifestEntry; plan?: CheckoutPlan };
	'shell:myApps': Record<string, never>;
	'shell:accountUpdate': ConnectResult;
	'shell:sidebarCollapsing': Record<string, never>;
	'shell:themeChange': { tokens: Record<string, string> };
	'shell:statusChange': { message: string | null };
	'shell:event': { event: unknown };
}
