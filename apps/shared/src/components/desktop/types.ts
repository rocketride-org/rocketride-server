// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP TYPES — the shared desktop page's public type surface
// =============================================================================
//
// The desktop (greeting + app-card grid) is ONE
// shared component consumed by every host that shows a launcher: the OSS
// hello app, the SaaS home app, and rocket-ui's Desktop document page. The
// component is self-contained for server interactions — version rails,
// overrides, desktop remove, unsubscribe, subscription status — through an
// internal default adapter; hosts only supply the app list and chrome.

import type { CSSProperties, ReactNode } from 'react';
import type { IGuidedTourStop } from 'shell';

// =============================================================================
// APP SHAPE
// =============================================================================

/**
 * The app facts the desktop renders — a structural subset of BOTH manifest
 * entry shapes in play (the workspace's `AppManifestEntry` and the SDK's
 * ConnectResult entry), so `useWorkspace().appManifest` and
 * `useSubscriptions().desktopApps` assign unchanged.
 */
export interface DesktopApp {
	/** Stable unique app identifier. */
	id: string;
	/** Module Federation container name. */
	moduleId: string;
	/** Display name. */
	name: string;
	/** Short description shown on the card. */
	description?: string;
	/** URL to the app's icon. */
	icon?: string;
	/** Categories; the first one becomes the card's sublabel. */
	categories?: string[];
	/** Resolved app version (semver) for the version chip. */
	version?: string;
	/** Registry version number the entry resolves to (the current marker). */
	registryVersion?: number;
	/** True when the entry is a dev-overlay override (live watch build). */
	dev?: boolean;
	/**
	 * `'pipe'` on an AGENT tile: a published pipeline (plan 9.1). The tile
	 * opens `hostAppId` bound to `pipe` (`?pipe=<address>`); `id` is the
	 * address and `moduleId` the host's module. Absent on an app.
	 */
	kind?: 'app' | 'pipe';
	/** An agent tile's address `developerId.pipeId`. */
	pipe?: string;
	/** The app an agent tile opens. */
	hostAppId?: string;
}

// =============================================================================
// QUOTES
// =============================================================================

/** A header quote with its attribution. No longer drawn; the type stays for older hosts. */
export interface DesktopQuote {
	/** The quote text (rendered inside typographic quotes). */
	quote: string;
	/** Who said it. */
	who: string;
	/** Where it was said (venue, publication, platform). */
	audience: string;
	/** When (display string, e.g. "March 2023"). */
	date: string;
}

// =============================================================================
// VERSION SWITCHER
// =============================================================================

/** One deduplicated row of the version drop list. */
export interface DesktopVersionRow {
	/** Registry version number (the launch key — monotonic, never semver-compared). */
	registryVersion: number;
	/** Artifact semver for display. */
	appVersion: string;
	/** Rung handles pinning this version (e.g. '@team', 'in review'). */
	handles: string[];
}

/** A session version override as the desktop reads/writes it. */
export interface DesktopVersionOverride {
	/** Registry version number to serve. */
	version: number;
	/** Display semver of that version. */
	appVersion?: string;
}

// =============================================================================
// ADAPTER
// =============================================================================

/**
 * Server/runtime operations behind the desktop's affordances.
 *
 * The component builds an internal default from the shell runtime (the
 * ConnectionManager client + session version overrides); hosts normally never
 * pass one. Every member is optional — a missing member hides only the
 * affordance it powers (e.g. no `applyVersionOverride` → the version chip is
 * a plain label).
 */
export interface DesktopAdapter {
	/** Built, servable versions for an app, newest first. */
	listVersions?(appId: string): Promise<DesktopVersionRow[]>;
	/** The caller org's developer id ('' when none is claimed). */
	getDeveloperId?(): Promise<string>;
	/**
	 * Subscribe to events that invalidate the developer id (org switch,
	 * sign-in/out). Returns the unsubscribe function.
	 */
	onDeveloperIdChanged?(resolve: () => void): () => void;
	/** Read an app's session version override, if any. */
	getVersionOverride?(appId: string): DesktopVersionOverride | null;
	/**
	 * Apply (or clear, with null) a session version override. May return
	 * 'reload-required' when only a fresh boot can register the change.
	 */
	applyVersionOverride?(appId: string, moduleId: string, override: DesktopVersionOverride | null): string | void;
	/**
	 * Add a reachable app to the user's desktop (the first-use answer starts a
	 * desktop with this). A returned promise that rejects tells the desktop the
	 * add failed, and it names the app to the person.
	 */
	addApp?(appId: string): void | Promise<void>;
	/**
	 * Remove an app from the user's desktop (keeps any subscription). The
	 * first-use answer waits for a returned promise; the tile's Remove does not.
	 */
	removeApp?(appId: string): void | Promise<void>;
	/** Cancel a paid app's subscription (also removes it from the desktop). */
	unsubscribeApp?(appId: string): void;
	/** Subscription status for an app ('past_due' blocks launch). */
	getStatus?(appId: string): string | undefined;
}

// =============================================================================
// FIRST USE
// =============================================================================

/**
 * What a host turns on for a user's first visit to the desktop. The guided
 * tour always runs, once; what the workspace remembers about it is the
 * shell's first-use record (components/workspace/firstUse).
 */
export interface DesktopFirstUse {
	/**
	 * Ask "Where do you want to start?" before the tour and start the
	 * desktop from the answer (firstUseApps.ts). Off (the default), a person
	 * in their own workspace on a host with `welcome` starts with
	 * START_APPS.builder (RocketRide and Playground) right after the name
	 * step, as if they had answered "Build your own".
	 */
	askMode?: boolean;
	/**
	 * Open the first visit with "What should we call you?", prefilled with
	 * the name the sign-in has; Continue saves it to the person's profile.
	 * Then a person in their own workspace gets the question (with
	 * `askMode`) or starts with the builder's apps (without it), and a person
	 * invited into someone else's workspace hears what was set up for them,
	 * with a choice of the tour or the Desktop.
	 */
	welcome?: boolean;
	/**
	 * Told true when the name step opens, and false (with the name) once the
	 * person confirms one or the step goes. A host draws its avatar without
	 * initials while it is true.
	 */
	onNameWaiting?: (waiting: boolean, name?: string) => void;
	/**
	 * Tour stops for the HOST's own chrome (its nav, its account menu). A
	 * stop with the id 'account', and any after it, come last; the others
	 * come before the Desktop's pencil stop. Shown again from the account
	 * menu, the tour leaves the account stop out. Only `id`, `selector`,
	 * `title` and `text` are used.
	 */
	tourStops?: readonly IGuidedTourStop[];
	/** The same stops, worded for who the tour is for; when given, used in place of `tourStops`. */
	tourStopsFor?: (who: DesktopTourWho) => readonly IGuidedTourStop[];
}

/** Who a first-visit tour is for (the host's tour stops can fit their words to it). */
export interface DesktopTourWho {
	/** 'invite' for a person invited into someone else's workspace, else their first-use answer. */
	kind: 'invite' | 'builder' | 'user' | undefined;
	/** True for an admin of the workspace. */
	admin: boolean;
	/** True on a phone-sized window. */
	phone: boolean;
	/** True on the first tour, false when it is shown again from the account menu. */
	first: boolean;
	/** The workspace's name. */
	workspace: string;
}

// =============================================================================
// VIEW PROPS
// =============================================================================

/** Props for the shared DesktopView component. */
export interface DesktopViewProps {
	/** Apps to show, in render order (hosts filter/sort before passing). */
	apps: DesktopApp[];
	/**
	 * Launch handler for APP tiles. Default: emit `shell:switchApp` on the
	 * connection manager — correct for every in-shell host. An agent tile
	 * always opens its host app bound to its pipe (`shell:switchApp` with
	 * `{ appId: hostAppId, params: { pipe } }`): an app id alone cannot
	 * carry the binding.
	 */
	onLaunch?: (appId: string) => void;
	/** First name for the greeting ("Good morning, Ada"); omitted, the greeting alone ("Good morning"). */
	greetingName?: string;
	/** Fixed header text replacing the greeting (e.g. a logged-out welcome). */
	greetingOverride?: string;
	/**
	 * The host is still asking the person what to call them: the greeting
	 * leaves the name out and the edit pencil is hidden. When it turns false
	 * the name and the pencil fade in. Default false.
	 */
	nameWaiting?: boolean;
	/** No longer drawn; accepted so older hosts still compile. */
	showQuote?: boolean;
	/**
	 * Show the header row entirely (greeting and pencil; default true).
	 * False renders just the card grid — picker/compact surfaces.
	 */
	showHeader?: boolean;
	/**
	 * Allow Remove in the tile menu (default true; it also needs the
	 * adapter's removeApp or unsubscribeApp member).
	 */
	allowRemove?: boolean;
	/** Theme-adaptive icon override; default is each app's manifest icon. */
	resolveIcon?: (app: DesktopApp) => string | undefined;
	/** Server adapter override; omit to use the built-in shell-runtime one. */
	adapter?: DesktopAdapter;
	/** CSS selector of the host's top bar: the upper edge for popups the Desktop places (absent: the viewport top). */
	popoverBoundarySelector?: string;
	/** No longer drawn; accepted so older hosts still compile. */
	subtitle?: string;
	/** Message for a Desktop with no apps and no way to add one. */
	emptyMessage?: string;
	/**
	 * Opens the host's Catalog. Given, the grid ends with an "Add apps and
	 * agents" tile that calls it, so an empty desktop still shows the way to
	 * fill it.
	 */
	onAddApps?: () => void;
	/** The first-run experience; omitted, the desktop shows none. */
	firstUse?: DesktopFirstUse;
	/**
	 * Extra attributes spread onto the greeting heading — the one element
	 * that carries the user's real first name. Hosts whose telemetry uses
	 * its own masking selector add that marker here; the built-in
	 * `data-rr-private` (home-ui's replay mask / click-capture ignore)
	 * is always present and cannot be removed.
	 */
	greetingAttrs?: Record<string, string>;
	/** Extra styles merged onto the root (padding/width belong to the host). */
	style?: CSSProperties;
	/** Content the host shows above the app cards, at the page's width: for example the org's plan and token balance. Nothing is rendered when it is absent. */
	aboveApps?: ReactNode;
	/** Where the host's account button is, for the plan box: given, the box hangs under it at the window's right edge (from 760px wide). Absent: the box sits in the desktop's own column, as before. */
	planRail?: { right: number; top: number };
	/** Opt in to the Day 1 look (one group of up to six apps, centred, the greeting sized to the window). Off by default. */
	composed?: boolean;
	/** Show Find in the header row: filters tiles by name and lists team and workspace apps not on the Desktop. Default false. */
	find?: boolean;
	/** Find's "Search the Catalog": open the Catalog with this text in its search field. Absent: the button falls back to onAddApps. */
	onSearchCatalog?: (text: string) => void;
	/** Where the host wants the Find field drawn (for example its own top bar). Absent: the field stays in the header row. */
	findTarget?: HTMLElement | null;
	/** Told when the Desktop goes into edit mode and when it leaves it (also when it unmounts mid-edit). */
	onEditingChange?: (editing: boolean) => void;
}
