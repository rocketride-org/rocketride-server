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
// APP BUILDER PROVIDER — the `app:<appId>` document surface
// =============================================================================

/**
 * Direct-mounts the shared AppBuilderScreen for one app document (opened by
 * the sidebar's MY APPS list as the static doc `app:<appId>`). The web
 * host: the adapter wraps the live client, and the preview is a same-origin
 * iframe of this very shell. There is NO Code tab here — the workspace
 * Explorer + file-editor tabs are the code surface; the dev session runs
 * headless (models + design loop) and adopts those tabs' saves off the
 * notification bus.
 *
 * The preview is LIVE only — `?appid=<id>&rrdev=1`: the dev-flavor shell;
 * the session injects the LINKED build via registerLocalApp after the
 * rrdev:auth handshake. Save-to-render with Fast Refresh. (Server-built
 * versions are verified from the Deploy stage, same as VS Code.)
 *
 * The debug verb opens the LIVE preview in a new browser tab; the session
 * switches its injection target to the tab (same-origin window handle), so
 * DevTools debugs the real linked app against VFS sources.
 *
 * The document is STATIC — the shell's dirty/save hooks never fire; the
 * Code pane owns its whole save lifecycle.
 */

import React, { useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { appSlugOf, devContainerNameOf, registryIdOf } from 'rocketride';
import type { CSSProperties } from 'react';
import { keepKeyboard, type KeyboardKeeper } from './releaseFocus';
import { pauseWhenAway, type PreviewPause } from './framePause';
import { useShellConnection, ConnectionManager, scopedPrefs, Banner, Button, EmptyState } from 'shell';
import { AgentWatchSlot } from 'shared/components/agent-watch/AgentWatchSlot';
import { AppBuilderScreen } from 'shared/tools/appdev/views';
import type { AppSummary, WatchStatus } from 'shared/tools/appdev';
import { pickStoredApp, readAppPackage, scanApps } from './session/appStore';
import { getWorkspaceVfs } from '../workspace/vfs/workspace';
import type { StoredApp } from './session/appStore';
import { createWebAppBuilderHost, uploadAppVersion } from './session/webHost';
import { createDevPreviewPage } from './session/devPreviewPage';
import { keepPictures, type PictureKeeper } from './appPicture';
import { builderSession, HELD_MESSAGE, type WebDevSession } from './session/devSession';
import { documentApprovalSlot, workingCopyGone } from './session/savedApproval';
import { builderUri } from '../../agent/userView';
import { answerPreviewMessage } from './session/previewHandshake';
import { appPrefsStore } from '../devtools/devToolPins';
import { getDocs } from '../../docs';
import { useBuilderLayout, useRocketMode } from '../mode/rocketMode';
import { StageBar } from '../mode/builderStage';
import { useLongWait } from '../mode/stageMotion';
import { closeBeside } from '../mode/stagePlace';
import { BuilderPreviewBar, FixButton, type PreviewFrame } from './BuilderPreviewBar';
import { FirstBuildCover, useFirstBuild } from './FirstBuildCover';
import { PublishPanel } from './PublishPanel';
import { BUILD_FAILED, buildingTitle, failureShownBy, previewCover } from './firstBuild';

// =============================================================================
// STYLES
// =============================================================================

const styles: Record<string, CSSProperties> = {
	root: {
		position: 'relative',
		flex: 1,
		minHeight: 0,
		minWidth: 0,
		display: 'flex',
		flexDirection: 'column',
		background: 'var(--rr-bg-default)',
	},
	loading: {
		flex: 1,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		fontSize: 12.5,
		color: 'var(--rr-text-secondary)',
	},
	body: { position: 'relative', flex: 1, minHeight: 0, minWidth: 0 },
	screen: { height: '100%' },
	// the agent's copy in a corner over the person's app, which stays usable around it
	agentCopy: { position: 'absolute', right: 12, bottom: 12, zIndex: 2, width: 'min(420px, 70%)' },
	previewRoot: {
		position: 'absolute',
		inset: 0,
		display: 'flex',
		flexDirection: 'column',
		borderRadius: 'inherit',
	},
	// borderRadius:'inherit' down the chain: composited iframes do not
	// reliably take an ancestor's rounded overflow clip.
	iframeWrap: {
		position: 'relative',
		flex: 1,
		minHeight: 0,
		borderRadius: 'inherit',
		overflow: 'hidden',
	},
	iframe: {
		width: '100%',
		height: '100%',
		border: 'none',
		background: 'var(--rr-bg-default)',
		borderRadius: 'inherit',
	},
	// Over the preview while it shows no build of the app: the held message and the user's Approve and run, or what the build is doing.
	coverOverlay: {
		position: 'absolute',
		inset: 0,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		padding: 16,
		background: 'var(--rr-bg-default)',
	},
	// Over a paused app (framePause.ts), and never in the way of the press that wakes it.
	playHint: {
		position: 'absolute',
		left: '50%',
		bottom: 12,
		transform: 'translateX(-50%)',
		padding: '3px 10px',
		borderRadius: 999,
		fontSize: 11.5,
		color: 'var(--rr-text-secondary)',
		background: 'var(--rr-bg-default)',
		border: '1px solid var(--rr-border)',
		pointerEvents: 'none',
	},
	// Above the preview, never over it: a failed build told beside the preview's own sign-in (failureShownBy `banner`).
	failure: { flexShrink: 0, maxHeight: 120, overflowY: 'auto', padding: 8, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' },
};

// =============================================================================
// PREVIEW SURFACE
// =============================================================================

/** How long after a build the app is left running: check_app reads its errors for 1.8 s after one (appCheck.ts). */
const RUNS_AFTER_BUILD_MS = 3000;

/** How long an app is off Builder's stage before its preview is unloaded. What it held in memory is lost, as in a reload. */
const UNLOAD_AFTER_MS = 5 * 60_000;

/**
 * Where this app is on Builder's stage. `parked`: it left the stage and keeps its box there (RocketApp's
 * parkedStyle), so its preview is not drawn, which stops its animation frames. `hidden`: off the stage with no box,
 * as it was never shown there. Always `shown` in Coder.
 */
export const PreviewPlace = React.createContext<'shown' | 'parked' | 'hidden'>('shown');

/**
 * The preview surface: the same-origin shell iframe on the rrdev
 * linked-preview URL. Kept visibility:hidden until the document loads
 * (hidden panels report zero dimensions with display:none — never that).
 *
 * @param props.liveUrl - The rrdev linked-preview URL.
 * @param props.reloadSeq - Bumping remounts the iframe.
 * @param props.onIframe - Exposes the live iframe element to the provider.
 * @param props.held - The held builder's message and Approve and run action, shown over the preview while
 *   it waits for an approval with nothing built (WebDevSession.awaitingApproval); null otherwise. `byChat`:
 *   a Rocket chat's approval may let the changes in too (an agent-opened builder), not only the user's.
 *   Null too while the agent works in the chat beside the app: its files may be half written, so there is nothing to run yet.
 * @param props.waiting - What the build is doing while no build of the app is in the preview (previewCover:
 *   building, or failed with its reason), shown over the preview shell, which has nothing of the app to show
 *   until one is; null otherwise. Without a title it only covers. `action`: Builder's Fix it, under a failed build told here.
 * @param props.failure - Why the build failed, told in a banner above the preview while nothing covers it and no bar
 *   tells it (Coder, under the preview's own sign-in: failureShownBy `banner`); null otherwise.
 * @param props.keepsKeyboard - Builder's stage, where a chat is beside the app: the app has the keyboard only while the person is in it.
 *   The held page is in Builder's words there, and the app fades in once it is loaded and nothing covers it.
 * @param props.name - The app's name, for the held page on Builder's stage.
 * @param props.unloaded - There is no iframe: the app was off the stage for long (UNLOAD_AFTER_MS).
 * @param props.runs - A build or a check needs the app running, so it is not paused (framePause.ts).
 */
const PreviewSurface: React.FC<{
	liveUrl: string;
	reloadSeq: number;
	onIframe: (el: HTMLIFrameElement | null) => void;
	held: { onReload: () => void; byChat: boolean } | null;
	waiting: { title?: string; description?: string; action?: React.ReactNode } | null;
	failure: { reason?: string } | null;
	keepsKeyboard: boolean;
	name: string;
	runs: boolean;
	unloaded: boolean;
}> = ({ liveUrl, reloadSeq, onIframe, held, waiting, failure, keepsKeyboard, name, runs, unloaded }) => {
	const [loaded, setLoaded] = useState(false);
	// on Builder's stage the app fades in when its cover lifts (a build has loaded: showsBuild), not under it
	const up = loaded && !held && !waiting;
	// step: a reload starts hidden again, and so does an app loaded again after it was unloaded
	useEffect(() => {
		setLoaded(false);
		if (unloaded) pause.current?.watch(null);
	}, [reloadSeq, unloaded]);
	// step: the app may not take the keyboard by itself, as it loads or reloads: only by a press inside it, or by Tab
	const rootRef = useRef<HTMLDivElement | null>(null);
	const keeper = useRef<KeyboardKeeper | null>(null);
	// step: nor does it draw its animation frames while the person is elsewhere: its last drawing stays
	const pause = useRef<PreviewPause | null>(null);
	const [paused, setPaused] = useState(false);
	useEffect(() => {
		if (!keepsKeyboard) return;
		const frame = () => rootRef.current?.querySelector('iframe') ?? null;
		keeper.current = keepKeyboard(window, frame);
		pause.current = pauseWhenAway(window, setPaused);
		// an app that loaded in Coder is already there
		keeper.current.watch(frame()?.contentWindow ?? null);
		pause.current.watch(frame()?.contentWindow ?? null);
		return () => {
			keeper.current?.stop();
			keeper.current = null;
			pause.current?.stop();
			pause.current = null;
		};
	}, [keepsKeyboard]);
	// step: never under a cover, nor while a build or a check needs it running
	useEffect(() => {
		pause.current?.allow(keepsKeyboard && up && !runs);
	}, [keepsKeyboard, up, runs]);
	return (
		<div ref={rootRef} style={styles.previewRoot}>
			{failure && (
				<div style={styles.failure}>
					<Banner variant="error">{BUILD_FAILED} {failure.reason}</Banner>
				</div>
			)}
			<div style={styles.iframeWrap}>
				{!unloaded && <iframe
					key={reloadSeq}
					ref={onIframe}
					src={liveUrl}
					title="App preview"
					style={{ ...styles.iframe, visibility: loaded ? 'inherit' : 'hidden', ...(keepsKeyboard ? { opacity: up ? 1 : 0, transition: up ? 'opacity 200ms' : 'none' } : {}) }}
					onLoad={(e) => {
						setLoaded(true);
						keeper.current?.watch(e.currentTarget.contentWindow);
						pause.current?.watch(e.currentTarget.contentWindow);
					}}
				/>}
				{paused && up && <div style={styles.playHint}>Paused. Click to resume</div>}
				{held && (
					<div style={styles.coverOverlay}>
						<EmptyState
							title={keepsKeyboard ? `${name} is ready to run` : HELD_MESSAGE}
							description={keepsKeyboard ? undefined : held.byChat ? 'Rocket changed this app. Its changes run here once you approve them, or once a Rocket chat does.' : 'Rocket changed this app. Its changes run here once you approve them.'}
							action={<Button variant="primary" small onClick={held.onReload}>Approve and run</Button>}
						/>
					</div>
				)}
				{!held && waiting && (
					<div style={styles.coverOverlay}>
						{waiting.title && <EmptyState title={waiting.title} description={waiting.description} action={waiting.action} />}
					</div>
				)}
			</div>
		</div>
	);
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Resolves the app's working copy, runs the dev session, and mounts the
 * shared AppBuilderScreen with the web host adapter.
 *
 * @param props.uri - The document URI (`app:<appId>`).
 * @param props.folder - The app folder under apps/ when the document was opened by folder (builderDocKey):
 *   exactly that folder is shown, never another folder that shares the manifest id. Without it, the first
 *   folder scanApps finds with the id, as the Apps list opens it.
 */
const AppBuilderProvider: React.FC<{
	uri: string;
	folder?: string;
}> = ({ uri, folder }) => {
	const { client, isConnected } = useShellConnection();
	const appId = uri.slice('app:'.length);
	// Builder mode is for building by talking to the agent: the document is the
	// running app alone. The screen keeps its preview mounted across a switch.
	const previewOnly = useRocketMode().mode === 'builder';
	// Builder's stage: this app's bar replaces the preview toolbar, and Publish opens over the app
	const stageOn = useBuilderLayout();
	const stageOnRef = useRef(stageOn);
	stageOnRef.current = stageOn;
	const [frame, setFrame] = useState<PreviewFrame>('fill');
	const [publishing, setPublishing] = useState<false | 'panel' | 'history'>(false);
	const [publishBusy, setPublishBusy] = useState(false);

	// ── Resolve the working copy ─────────────────────────────────────────
	const [stored, setStored] = useState<StoredApp | null | undefined>(undefined);
	// Completed scans, counted: a scan that finds no copy again (null twice) changes nothing in `stored`, and the
	// removal check below must still run after it
	const [scans, setScans] = useState(0);
	useEffect(() => {
		if (!client || !isConnected) return;
		let cancelled = false;
		void scanApps({ readAhead: stageOnRef.current }).then((apps) => {
			if (cancelled) return;
			// step: an open by folder shows that folder only, and only while its manifest still has the id
			setStored(pickStoredApp(apps, appId, folder));
			setScans((n) => n + 1);
		});
		return () => {
			cancelled = true;
		};
	}, [client, isConnected, appId, folder]);

	// ── The dev session (models + design loop) ───────────────────────────
	// Keyed on the working copy's VALUES, not the `stored` object identity:
	// the scan effect mints a fresh object on every reconnect, and rebuilding
	// the live session from it would dispose the Monaco models (unsaved edits
	// included) for a layout that did not change.
	const storedFolder = stored?.folder;
	const storedName = stored?.name;
	const [session, setSession] = useState<WebDevSession | null>(null);
	/**
	 * The working copy (folder and name) whose session of a builder opened by folder was made the user's, by their
	 * own approval (approveByUser) or by the user's approval kept with the document (WebDevSession.restoreSaved):
	 * a re-scan's new session of exactly that copy is the user's too; one of another folder or name starts held.
	 */
	const userApprovedRef = useRef<{ folder: string; name: string } | null>(null);
	/** The folder whose session held the agent's changes (holdsAgentChanges) when a re-scan replaced it: its replacement holds them too. */
	const heldFolderRef = useRef<string | null>(null);
	useEffect(() => {
		if (!client || !storedFolder || storedName === undefined) return;
		// step: the user's approval belongs to the copy it was given for, never to another folder or name
		const approval = userApprovedRef.current;
		if (approval && (approval.folder !== storedFolder || approval.name !== storedName)) userApprovedRef.current = null;
		// step: a replaced session's hold of the agent's changes carries over: the files the new one reads hold them
		const holdAgentChanges = heldFolderRef.current === storedFolder;
		heldFolderRef.current = null;
		// step: a builder opened by folder is the agent's (show_view), fresh or restored after a page reload: it
		// adopts no change on its own, and every session of it, a split's or a re-scan's too, links the folder's
		// last approved build and builds the files only through an approval. One the user opened, or made theirs
		// with Approve and run, keeps the default and re-renders on every save, until it holds the agent's changes.
		// Every session of a builder opened by folder keeps what an approval let it run with the document, and a
		// held one runs it again with nothing asked while the files are exactly that (documentApprovalSlot)
		const docs = getDocs();
		const saved = folder !== undefined && docs ? documentApprovalSlot(docs, builderUri(appId, folder)) : undefined;
		const next = builderSession(client, appId, storedFolder, storedName, { byFolder: folder !== undefined && userApprovedRef.current === null, holdAgentChanges, saved });
		setSession(next);
		void next.open();
		return () => {
			if (next.holdsAgentChanges) heldFolderRef.current = storedFolder;
			// step: a session of a builder opened by folder that is the user's now was made theirs by an approval of theirs
			if (folder !== undefined && !next.agentOpened) userApprovedRef.current = { folder: storedFolder, name: storedName };
			next.dispose();
			setSession(null);
		};
	}, [client, storedFolder, storedName, appId, folder]);

	// ── A document whose folder is gone keeps no approval ────────────────
	// The document names its folder; once no working copy answers to it (the folder renamed or removed, or its
	// manifest id changed), the approval kept with it is dropped, so it can never cover another folder's files. A scan
	// also leaves out a folder it could not read, so the drop waits for the folder itself to confirm it (workingCopyGone),
	// asked again after every completed scan that finds no copy (`scans`), so a check that could not tell once (the store
	// unreachable) is repeated once a reconnect's scan can ask.
	useEffect(() => {
		const docs = getDocs();
		if (stored !== null || folder === undefined || !docs) return undefined;
		let cancelled = false;
		void workingCopyGone(appId, folder, getWorkspaceVfs()).then((gone) => {
			if (!cancelled && gone) documentApprovalSlot(docs, builderUri(appId, folder)).write(null);
		});
		return () => {
			cancelled = true;
		};
	}, [stored, scans, appId, folder]);

	// ── Preview state ────────────────────────────────────────────────────
	const [reloadSeq, setReloadSeq] = useState(0);
	const iframeRef = useRef<HTMLIFrameElement | null>(null);
	const debugWindowRef = useRef<Window | null>(null);

	// ── Held with nothing approved ───────────────────────────────────────
	// A held builder (the agent's, by folder) whose build stopped for want of an approval, with no build in
	// the preview, says so over the preview and offers the user's own Approve and run. So does a builder the
	// user opened once it holds a change the agent wrote (WebDevSession.holdsAgentChanges).
	// Until a build of the app has loaded into the preview, its shell has nothing of the app to show, so the
	// preview says what the build is doing instead (previewCover).
	const [awaitingApproval, setAwaitingApproval] = useState(false);
	const [unbuilt, setUnbuilt] = useState(false);
	const [showsBuild, setShowsBuild] = useState(false);
	const [watch, setWatch] = useState<WatchStatus>({ state: 'idle' });
	// step: during a build and just after it the app runs and draws, shown or not: check_app reads its errors then
	const building = watch.state === 'building' || watch.state === 'installing';
	const [justBuilt, setJustBuilt] = useState(false);
	useEffect(() => {
		if (building) {
			setJustBuilt(true);
			return undefined;
		}
		const timer = setTimeout(() => setJustBuilt(false), RUNS_AFTER_BUILD_MS);
		return () => {
			clearTimeout(timer);
		};
	}, [building]);
	const place = useContext(PreviewPlace);
	const parked = place === 'parked';
	// the preview was unloaded; `reloading` lasts until the app is up again, for what its cover says
	const [asleep, setAsleep] = useState(false);
	const [reloading, setReloading] = useState(false);
	useEffect(() => {
		if (!session) {
			setAwaitingApproval(false);
			setUnbuilt(false);
			setShowsBuild(false);
			setWatch({ state: 'idle' });
			return;
		}
		const read = (): void => {
			// on Builder's stage the last approved build stays on screen and usable: its bar says that changes wait
			setAwaitingApproval(session.awaitingApproval && !(stageOn && session.showsBuild));
			setUnbuilt(session.hasUnbuiltChanges);
			setShowsBuild(session.showsBuild);
			setWatch(session.watch);
		};
		const off = session.subscribeWatch(read);
		const offUnbuilt = session.subscribeUnbuilt(read);
		const offPreview = session.subscribePreview(read);
		return () => {
			off();
			offUnbuilt();
			offPreview();
		};
	}, [session, stageOn]);

	// ── The app's picture for Builder's start screen (appPicture.ts) ─────
	const pictures = useRef<PictureKeeper | null>(null);
	useEffect(() => {
		if (!session || !previewOnly) return undefined;
		const keeper = keepPictures(session);
		pictures.current = keeper;
		return () => {
			keeper.stop();
			pictures.current = null;
		};
	}, [session, previewOnly]);
	// step: a layout effect's cleanup, since the preview is still in the page then, also when the document closes
	useLayoutEffect(() => {
		if (place !== 'shown') return undefined;
		return () => {
			pictures.current?.leave();
		};
	}, [place]);

	/**
	 * The preview's reload (the held panel's Approve and run, the bar's Run changes and Refresh): on a held
	 * builder, or one of the user's that holds the agent's changes, it is the user's own approval
	 * (approveByUser), then the preview reloads and builds.
	 */
	const reloadPreview = useCallback((): void => {
		session?.approveByUser();
		setReloadSeq((n) => n + 1);
	}, [session]);

	// ── Preview session (parity with the VS Code panel) ──────────────────
	// Two principals, one precedence: the PREVIEW's own session (an explicit
	// sign-in through the auth popup) outranks INHERITANCE of this builder
	// shell's session, which the Inherit Auth checkbox gates. The devReady
	// answer below is the single place the decision is applied.
	const [inheritAuth, setInheritAuth] = useState(true);
	const [previewToken, setPreviewToken] = useState('');
	const previewAuthRef = useRef({ inherit: true, preview: '' });
	previewAuthRef.current = { inherit: inheritAuth, preview: previewToken };

	/** The definitive session answer for a preview boot (see above). */
	const previewSessionToken = useCallback((): string => {
		const { inherit, preview } = previewAuthRef.current;
		// Through loadToken(), NOT raw localStorage: when this shell is
		// itself an embedded dev preview (VS Code hosting), its adopted
		// token lives in the frame-local store (devGate.tokenStore).
		return preview || (inherit ? ConnectionManager.getInstance().loadToken() : '');
	}, []);

	// The auth popup's result (the preview's Sign In click): the popup
	// broadcasts the fresh session over rr:auth. Capturing it HERE is what
	// makes it stick — the preview frame's own copy is frame-local and dies
	// on the adoption reboot, after which the devReady answer must carry it.
	useEffect(() => {
		const channel = new BroadcastChannel('rr:auth');
		channel.onmessage = (e: MessageEvent) => {
			const data = e.data as { type?: string; token?: string } | undefined;
			if (data?.type === 'login' && data.token) setPreviewToken(data.token);
		};
		return () => channel.close();
	}, []);

	// Toggling Inherit Auth (or a preview session arriving/clearing) re-answers
	// the RUNNING preview so it adopts the new state without waiting for a boot.
	const authAnswerMountedRef = useRef(false);
	useEffect(() => {
		if (!authAnswerMountedRef.current) {
			authAnswerMountedRef.current = true;
			return;
		}
		const token = previewSessionToken();
		iframeRef.current?.contentWindow?.postMessage({ type: 'rrdev:auth', token }, window.location.origin);
		debugWindowRef.current?.postMessage({ type: 'rrdev:auth', token }, window.location.origin);
	}, [inheritAuth, previewToken, previewSessionToken]);

	// The preview page is AUTHORED by this builder (blob transport, injected
	// __rrDevBoot — see devPreviewPage.ts); the legacy ?appid&rrdev=1 URL is
	// only the fallback when the shell index cannot be fetched. The blob is
	// revoked when the app (or the builder) goes away — the preview's
	// lifetime is the builder's lifetime, now visibly so.
	const legacyUrl = `${window.location.origin}/?appid=${encodeURIComponent(appId)}&rrdev=1`;
	const [liveUrl, setLiveUrl] = useState<string | null>(null);
	useEffect(() => {
		let cancelled = false;
		let revoke: (() => void) | null = null;
		void createDevPreviewPage(appId)
			.then((page) => {
				if (cancelled) {
					page.revoke();
					return;
				}
				revoke = page.revoke;
				setLiveUrl(page.url);
			})
			.catch(() => {
				if (!cancelled) setLiveUrl(legacyUrl);
			});
		return () => {
			cancelled = true;
			revoke?.();
			setLiveUrl(null);
		};
	}, [appId, legacyUrl]);

	// ── Preview handshake + feed routing ─────────────────────────────────
	// The embedded (or debug-tab) dev shell posts shell:devReady, waits for
	// rrdev:auth (its token store is frame-local in-memory), then the
	// session adopts it as the injection target (previewHandshake.ts).
	useEffect(() => {
		if (!session) return;
		const handler = (e: MessageEvent): void => {
			const fromIframe = iframeRef.current?.contentWindow && e.source === iframeRef.current.contentWindow;
			const fromDebug = debugWindowRef.current && e.source === debugWindowRef.current;
			if (!fromIframe && !fromDebug) return;
			const data = e.data as { type?: string } | undefined;
			if (data?.type === 'rrdev:signedOut') {
				// The preview user signed out: drop the preview session, or
				// the next devReady answer would resurrect it and make
				// sign-out impossible to test.
				setPreviewToken('');
				return;
			}
			// step: the embedded preview and the debug tab both become the
			// linked-injection target. The devReady answer applies the
			// preview-session precedence (explicit preview sign-in > Inherit
			// Auth > none — see above).
			void answerPreviewMessage(session, e.source as Window, e.data, previewSessionToken);
		};
		window.addEventListener('message', handler);
		return () => window.removeEventListener('message', handler);
	}, [session]);

	// ── Server build feed -> Console pane ────────────────────────────────
	useEffect(() => {
		if (!client || !session) return;
		client.addMonitor({ token: '*' }, ['deploy']).catch(() => { /* feed degrades */ });
		const unsub = ConnectionManager.getInstance().on('shell:event', ({ event }: { event: { event?: string; body?: { appId?: string; phase?: string; lines?: string[] } } }) => {
			const body = event?.body;
			// Build events carry the REGISTRY name (the slug inside the org's namespace)
			if (!body || body.appId !== registryIdOf(appSlugOf(appId), client.getAccountInfo()?.organization?.developerId)) return;
			if (event.event === 'apaevt_build' && Array.isArray(body.lines)) {
				for (const line of body.lines) session.pushConsole('log', `[build:${body.phase ?? '?'}] ${line}`);
			}
		});
		return () => {
			unsub();
		};
	}, [client, session, appId]);

	// ── App Builder UI prefs ─────────────────────────────────────────────
	// The app's OWN partition, `appdev`-namespaced so these cannot collide
	// with the app's runtime prefs. Same mechanism as every other pref —
	// this host used to keep its own localStorage bag while VS Code kept a
	// Memento one. The realm hub's mirror, not one per mount: StrictMode's
	// effect replay disposed a per-mount mirror before it ever hydrated.
	const appdevPrefs = useMemo(() => scopedPrefs(appPrefsStore(appId), 'appdev'), [appId]);

	// ── The host adapter ─────────────────────────────────────────────────
	const host = useMemo(() => {
		if (!client || !stored || !liveUrl) return null;
		// hasReviewLadder mirrors the server's account backend: only a server
		// declaring 'oss' publishes @public directly (same rule as VSCode).
		const hasReviewLadder = !(client.getAccountInfo()?.capabilities ?? []).includes('oss');
		return createWebAppBuilderHost({
			client,
			appId,
			prefs: appdevPrefs,
			folder: stored.folder,
			hasReviewLadder,
			previewUrl: liveUrl,
			session,
			onReloadPreview: reloadPreview,
			onOpenDebugTab: () => {
				// step: open the LIVE preview as a first-class tab; the
				// message handler above adopts it as the injection target
				debugWindowRef.current = window.open(liveUrl, '_blank');
			},
			onSetInheritAuth: setInheritAuth,
		});
	}, [client, stored, appId, liveUrl, session, appdevPrefs, reloadPreview]);

	const firstBuild = useFirstBuild(stageOn, appId, storedFolder, host, unbuilt);
	const mustRun = building || justBuilt || firstBuild.view !== null || !firstBuild.settled;

	// ── Unloading an app nobody looks at ─────────────────────────────────
	// Off the stage its frames stop, but its timers, sounds and requests go on. After a while there its iframe goes,
	// unless the session needs it (unloadPreview), and it is back at the render that shows the app, or that starts
	// work on it. The document, its session and its unsaved files stay.
	const idle = stageOn && place !== 'shown' && !mustRun && !firstBuild.running;
	const unloaded = asleep && (idle || !isConnected);
	useEffect(() => {
		if (!idle || asleep || !session || !isConnected) return undefined;
		// asked again each time around: what refused it once (a check, changes that wait) ends without a word here
		const timer = setInterval(() => {
			const win = iframeRef.current?.contentWindow;
			if (!win || !session.unloadPreview(win)) return;
			setAsleep(true);
			setReloading(true);
		}, UNLOAD_AFTER_MS);
		return () => clearInterval(timer);
	}, [idle, asleep, session, isConnected]);
	useEffect(() => {
		if (!unloaded) setAsleep(false);
	}, [unloaded]);
	useEffect(() => {
		if (showsBuild) setReloading(false);
	}, [showsBuild]);

	// ── Live manifest facts for the header ──────────────────────────────
	// `stored` stays FROZEN on purpose (the dev-session effect keys on its
	// folder/name values — re-scanning would tear the session down whenever
	// a manifest save changes them); the header overlays these instead,
	// refreshed whenever package.json changes.
	const [liveMeta, setLiveMeta] = useState<{ name?: string; version?: string; description?: string } | null>(null);
	const missedMeta = useRef(false);
	useEffect(() => {
		if (!client || !stored) return;
		// step: nobody sees the header of an unloaded app: it is read once when the app is back
		if (unloaded) {
			missedMeta.current = true;
			return;
		}
		// Through the view's change stream (staged writes tick it even when
		// nothing reaches the server); cross-page writes arrive as view
		// ticks too via the session's bus translation. The re-read is
		// cache-served except right after an actual change.
		const read = (): void => {
			void readAppPackage(stored.folder)
				.then((pkg) => {
					const m = (pkg.appManifest ?? {}) as Record<string, unknown>;
					setLiveMeta({
						name: typeof m.name === 'string' && m.name ? m.name : undefined,
						version: typeof pkg.version === 'string' ? pkg.version : undefined,
						description: typeof m.description === 'string' ? m.description : undefined,
					});
				})
				.catch(() => { /* unreadable mid-edit — keep the last header */ });
		};
		if (missedMeta.current) read();
		missedMeta.current = false;
		return getWorkspaceVfs().subscribe(read);
	}, [client, stored, unloaded]);

	// ── App summary for the screen header ────────────────────────────────
	const app: AppSummary | null = useMemo(() => {
		if (!stored) return null;
		return {
			id: stored.id,
			moduleId: devContainerNameOf(stored.id, client?.getAccountInfo()?.organization?.developerId),
			name: liveMeta?.name ?? stored.name,
			version: liveMeta?.version ?? (stored.version || undefined),
			status: 'local',
			description: liveMeta?.description ?? (stored.description || undefined),
		};
	}, [stored, liveMeta]);

	const loading = stored === undefined || !host || !app || !liveUrl;
	// on Builder's stage a short load says nothing: the bar alone, then the app
	const longLoad = useLongWait(stageOn && loading);

	// ── Render ───────────────────────────────────────────────────────────
	const waiting = (text: string) => <div style={styles.root}>{stageOn && <StageBar />}<div style={styles.loading}>{text}</div></div>;
	// on Builder's stage an app that is up stays mounted through a dropped connection, with what was typed in it
	if (!isConnected && !(stageOn && host && app && liveUrl)) return waiting(stageOn ? 'Connecting…' : 'Connect to a server to open the App Builder.');
	if (stored === null) return waiting(`No working copy for "${appId}" in your store.`);
	if (stored === undefined || !host || !app || !liveUrl) return waiting(stageOn && !longLoad ? '' : 'Loading app…');
	// a preview given no session (previewSessionToken: no sign-in of its own, Inherit Auth off) shows its own sign-in
	const signsIn = !previewToken && !inheritAuth;
	const cover = previewCover({ signsIn, awaitingApproval, showsBuild, watch: watch.state });
	// a failed build is told in one place: the cover, the stage's bar, or (Coder, under the preview's own sign-in) a banner
	const failureAt = failureShownBy({ signsIn, awaitingApproval, showsBuild, watch: watch.state, firstBuildCover: firstBuild.view !== null, bar: stageOn });

	const publishPanel = stageOn && publishing === 'panel';
	// off the stage or under the publish panel the app is not drawn, which stops its animation frames; its
	// timers, sounds and requests go on until it is unloaded
	const undrawn = stageOn && (parked || publishPanel) && !mustRun;
	return (
		<div style={styles.root}>
			{stageOn && (
				<BuilderPreviewBar
					host={host}
					appId={appId}
					name={app.name}
					offline={!isConnected}
					frame={frame}
					firstBuild={firstBuild.view !== null || !firstBuild.settled}
					unbuilt={unbuilt}
					running={firstBuild.running}
					awaiting={awaitingApproval}
					tellsFailure={failureAt === 'bar'}
					onFrame={setFrame}
					publishing={publishing !== false}
					publishBusy={publishBusy}
					onPublishing={(open) => setPublishing(open ? 'panel' : false)}
					onClose={() => {
						setPublishing(false);
						const docs = getDocs();
						if (docs) void closeBeside(docs);
					}}
				/>
			)}
			{/* One place in both modes, so a mode switch keeps the preview */}
			<div style={styles.body}>
				{/* hidden under the cover or the publish panel with its box kept: the app keeps its size, and keeps loading */}
				<div style={{ ...styles.screen, visibility: firstBuild.view || publishPanel ? 'hidden' : 'inherit', ...(undrawn ? { contentVisibility: 'hidden' } : {}) }}>
					<AppBuilderScreen
						host={host}
						app={app}
						previewOnly={previewOnly}
						show={stageOn && publishing === 'history' ? 'deploy' : undefined}
						previewFrame={stageOn ? frame : undefined}
						previewPane={
							<PreviewSurface
								name={app.name}
								keepsKeyboard={stageOn}
								runs={mustRun}
								unloaded={unloaded}
								liveUrl={liveUrl}
								reloadSeq={reloadSeq}
								onIframe={(el) => {
									iframeRef.current = el;
								}}
								held={cover === 'held' && !firstBuild.running ? { onReload: reloadPreview, byChat: session?.agentOpened === true } : null}
								waiting={unloaded || (reloading && cover === 'building') ? { title: `Loading ${app.name}` } : cover === 'held' && firstBuild.running ? { title: buildingTitle(app.name) } : cover === 'building' ? { title: firstBuild.settled ? buildingTitle(app.name) : undefined } : cover === 'failed' ? { title: BUILD_FAILED, description: watch.reason, action: stageOn ? <FixButton appId={appId} reason={watch.reason} offline={!isConnected} running={firstBuild.running} /> : undefined } : null}
								failure={failureAt === 'banner' ? { reason: watch.reason } : null}
							/>
						}
					/>
				</div>
				{publishPanel && client && (
					<PublishPanel
						host={host}
						name={app.name}
						orgName={client.getAccountInfo()?.organization?.name}
						registryId={registryIdOf(appSlugOf(appId), client.getAccountInfo()?.organization?.developerId)}
						offline={!isConnected}
						upload={() => uploadAppVersion({ client, folder: stored.folder, session }, '')}
						onBusy={setPublishBusy}
						onHistory={() => setPublishing('history')}
					/>
				)}
				{/* it holds the agent's copy itself: the agent tries the app before its first turn ends */}
				<FirstBuildCover build={firstBuild} name={app.name} watch={stageOn && !publishing ? host.agentWatch : undefined} />
				{stageOn && !publishing && !firstBuild.view && host.agentWatch && (
					<div style={styles.agentCopy}>
						<AgentWatchSlot place={host.agentWatch} variant="frame" />
					</div>
				)}
			</div>
		</div>
	);
};

export default AppBuilderProvider;
