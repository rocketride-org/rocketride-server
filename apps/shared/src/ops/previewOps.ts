// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// APP BUILDER OPS — declarations for the App Builder page's host verbs
// =============================================================================
//
// The App Builder page is a bus realm; these are the verbs only its HOST can
// serve: workspace file IO (the app folder is native on disk), the OS
// pickers, the dev-session inner loop, and the staged sign-in. The page's
// SDK half rides the brokered `client.app.*` / `client.deploy.*` ops through
// the shared adapter (shared/tools/appdev/busHost.ts) — never through here.
// DECLARATIONS ONLY — the VS Code implementation lives in
// apps/vscode/src/ops/previewOps.ts. The cloud host serves NONE of these
// (its file IO is the store VFS, declared with its own surface).
//
// IDENTITY: `app` is the APP ID — the panel's stable identity (panels,
// prefs, and dev sessions are all appId-keyed; the .rrapp trigger file is
// only VS Code's tab anchor and never crosses the bus).
// =============================================================================

import type { ShellOpMap, ShellOpSpec } from 'shell/src/ops/busOps';
import type { AppSummary, AppBuilderCapabilities, ListingDraft, ListingPatch, PreflightCheck } from '../tools/appdev/types';

/**
 * What `host.preview.load` answers: the page's full boot state. The
 * framework-global facts (connection, account/catalog, services) ride their
 * own mirror topics — this is only what is PER-APP and host-known.
 *
 * NOTE what is NOT here: the App Builder's UI preferences (stage, preview
 * layout, zoom, Inherit Auth). Those are PREFS, and prefs have exactly one
 * mechanism — the `app:<appId>` partition off the workspace manager's mirror.
 * A host neither stores nor delivers them.
 */
export interface AppBuilderLoadPayload {
	/** The app under construction (folder-scan truth, not the catalog row). */
	app: AppSummary;
	/** The preview shell URL (host setting ?? engine base, cache-busted). */
	previewUrl: string;
	/** Host affordances (fixed per host). */
	capabilities: AppBuilderCapabilities;
}

// RETAINED TOPICS / SIGNALS the App Builder page rides (host = the writer;
// all RETRACTED on panel close):
//   preview:app:<appId>:watch    RETAINED WatchStatus (the DEV badge)
//   preview:app:<appId>:dev      RETAINED {entry,manifest} (MF dev remote)
//   preview:app:<appId>:console  SIGNAL   ConsoleRow — signals, NOT
//                                   retained: the realm keeps its own bounded
//                                   backlog; retained replay would double-
//                                   print every startup line
//   preview:app:<appId>:errors   SIGNAL   AppErrorRow
// No credential rides a topic: the page asks host.preview.session at each
// mount and on every account change, and keeps none across either.

/**
 * What `host.preview.session` answers: the preview's credentials for the
 * identity the HOST is signed in as now. The page keeps none of them
 * across a mount or an identity: it asks again.
 */
export interface PreviewSessionPayload {
	/** The host's identity (user and organization); '' when it is signed out or not connected. */
	identity: string;
	/** The window's credential (the host connection's own, read at this ask); '' when there is no identity. */
	authToken: string;
	/** The preview's own sign-in for this app under this identity (host.preview.login); '' when none. */
	previewToken: string;
}

/** The App Builder page's host-verb op map. */
export interface PreviewHostOpMap extends ShellOpMap {
	/** The page's full boot state (see {@link AppBuilderLoadPayload}). */
	'host.preview.load': ShellOpSpec<{ app: string }, AppBuilderLoadPayload>;
	/** Full inner-loop reset: kill + reinstall + respawn the dev session
	 *  (emitOp). NOT the cloud's iframe remount — the semantics are host-
	 *  specific by design. */
	'host.preview.restart': ShellOpSpec<{ app: string }, void>;
	/** Reveals the app folder in the OS explorer (emitOp, hasNativeFiles). */
	'host.preview.reveal': ShellOpSpec<{ app: string }, void>;
	/** Runs the staged browser sign-in; resolves when the session lands (the
	 *  host keeps the token for this app and its identity; the page then asks
	 *  host.preview.session for it). LONG-LIVED — callers pass an explicit
	 *  generous timeoutMs. */
	'host.preview.login': ShellOpSpec<{ app: string }, void>;
	/** The preview's credentials for the host's identity now (see
	 *  {@link PreviewSessionPayload}): asked at each mount, on every account
	 *  change, and after host.preview.login resolves. */
	'host.preview.session': ShellOpSpec<{ app: string }, PreviewSessionPayload>;
	/** The preview signed itself out (rrdev:signedOut): the host drops the
	 *  app's preview token (emitOp). */
	'host.preview.signOut': ShellOpSpec<{ app: string }, void>;
	/** DEPLOY = zip the app folder from disk and upload it as the next
	 *  immutable registry version (the server builds the one true bundle). */
	'host.preview.deploy': ShellOpSpec<{ app: string; message: string }, void>;
	/** The current listing draft from the app's package.json (null = none). */
	'host.preview.loadListing': ShellOpSpec<{ app: string }, ListingDraft | null>;
	/** Persists the listing draft into the app's package.json. */
	'host.preview.saveListing': ShellOpSpec<{ app: string; draft: ListingPatch }, void>;
	/** Runs the listing pre-flight checks against the on-disk build. */
	'host.preview.preflight': ShellOpSpec<{ app: string }, PreflightCheck[]>;
	/** OS picker for PACKAGE › Assets (an image or a markdown file); answers
	 *  the file's name and bytes (base64), null on cancel. */
	'host.preview.pickAssetFile': ShellOpSpec<{ app: string; accept: 'image' | 'markdown' }, { name: string; dataB64: string } | null>;
	/** OS picker for an include FOLDER or FILE; answers the workspace-relative
	 *  POSIX path (no './' — include entries are workspace-relative), null on
	 *  cancel. */
	'host.preview.pickIncludePath': ShellOpSpec<{ app: string }, string | null>;
	/** One app-folder-relative text file (traversal-guarded, size-capped). */
	'host.preview.readTextFile': ShellOpSpec<{ app: string; relPath: string }, string | null>;
	/** One app-folder-relative image as a data: URI (null = unreadable,
	 *  unsupported, or over the cap). */
	'host.preview.readImage': ShellOpSpec<{ app: string; relPath: string }, string | null>;
	/** Writes one app-folder-relative file, folders created as needed: `text`
	 *  for UTF-8 content, `dataB64` for bytes (the bridge carries strings).
	 *  Traversal-guarded like the reads. */
	'host.preview.writeFile': ShellOpSpec<{ app: string; relPath: string; text?: string; dataB64?: string }, void>;
	/** Opens one app-folder-relative file in a text editor beside the App
	 *  Builder (PACKAGE › Assets "Open in editor"). */
	'host.preview.openFile': ShellOpSpec<{ app: string; relPath: string }, void>;
}
