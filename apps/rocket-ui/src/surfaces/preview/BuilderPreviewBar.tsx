// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The bar over the running app on Builder's stage: its name, what the build is doing, desktop or phone,
 * refresh, Publish and close. It stands in for the App Builder's toolbar and console there, so a failed
 * build shows its reason here, with one press that asks the agent to fix it.
 */

import React, { useContext, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { CSSProperties } from 'react';
import { ArrowLeft, Monitor, RefreshCw, Rocket, Smartphone } from 'lucide-react';
import { Button, commonStyles, Disclosure } from 'shell';
import type { IAppBuilderHost, WatchStatus } from 'shared/tools/appdev';
import { AgentSession } from 'shared/modules/agent/agent';
import { getDocs } from '../../docs';
import { ExpandButton, StageClose, StageTabs, useStageHasChat } from '../mode/builderStage';
import { sessionBeside } from '../mode/stagePlace';
import { chatAbout } from '../start/chatAbout';
import { BUILD_FAILED } from './firstBuild';
import { FirstHint } from '../tour/FirstHint';
import { PreviewPlace } from './AppBuilderProvider';

/** The two frames Builder offers. */
export type PreviewFrame = 'fill' | 'phone';

/** How long Refresh says it is refreshing when no build answers. */
const REFRESH_LIMIT_MS = 10_000;

const CSS = `
.rr-bar-refreshing { animation: rr-bar-turn .9s linear infinite; }
@keyframes rr-bar-turn { to { transform: rotate(360deg); } }
.rr-bar-publish button { padding-left: 12px; padding-right: 14px; font-weight: 600; gap: 7px; transition: transform .16s cubic-bezier(.2,.8,.2,1), box-shadow .16s ease; }
.rr-bar-publish button:not(:disabled):hover { transform: translateY(-1px); box-shadow: 0 4px 12px color-mix(in srgb, var(--rr-text-primary) 18%, transparent); }
.rr-bar-publish button:not(:disabled):active { transform: translateY(0); box-shadow: none; }
.rr-bar-rocket { transition: transform .22s cubic-bezier(.2,.8,.2,1); }
.rr-bar-publish button { min-width: 124px; justify-content: center; }
.rr-bar-swap { display: inline-flex; align-items: center; gap: 7px; animation: rr-bar-swap .2s cubic-bezier(.2,.8,.2,1); }
@keyframes rr-bar-swap { from { opacity: 0; transform: translateY(4px); } }
.rr-bar-back { transition: transform .22s cubic-bezier(.2,.8,.2,1); }
.rr-bar-publish button:not(:disabled):hover .rr-bar-back { transform: translateX(-2px); }
.rr-bar-publish button:not(:disabled):hover .rr-bar-rocket { transform: translate(2px, -2px); }
@media (prefers-reduced-motion: reduce) { .rr-bar-refreshing { animation: none; } .rr-bar-swap { animation: none; } .rr-bar-back { transition: none; } .rr-bar-publish button, .rr-bar-rocket { transition: none; } .rr-bar-publish button:not(:disabled):hover, .rr-bar-publish button:not(:disabled):hover .rr-bar-rocket { transform: none; } }
`;

const styles: Record<string, CSSProperties> = {
	bar: {
		display: 'flex',
		alignItems: 'center',
		gap: 4,
		height: 40,
		flexShrink: 0,
		padding: '0 8px 0 14px',
		background: 'var(--rr-bg-card)',
		borderBottom: '1px solid var(--rr-border)',
	},
	name: { ...commonStyles.textEllipsis, flex: '0 1000 auto', minWidth: 40, fontSize: 13, fontWeight: 600, color: 'var(--rr-text-primary)' },
	spacer: { marginLeft: 'auto' },
	publish: { marginLeft: 12 },
	failed: { flexShrink: 0, padding: '8px 14px', background: 'var(--rr-bg-surface-alt)', borderBottom: '1px solid var(--rr-border)', fontSize: 13, color: 'var(--rr-text-primary)' },
	failedLine: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, minHeight: 26 },
	reason: { maxHeight: 120, overflowY: 'auto', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontSize: 12, color: 'var(--rr-text-secondary)' },
};

/** What the bar says while a build runs; nothing once the app is up. */
const STATUS_TEXT: Partial<Record<WatchStatus['state'], string>> = { installing: 'Installing…', building: 'Building…', held: 'Waiting for your approval' };

/** Asks the agent, in the conversation beside the app, to fix the build that failed. */
async function askToFix(sessionId: string, reason: string): Promise<void> {
	const session = await AgentSession.getSession(sessionId);
	session.afterUndo(() => session.chat?.send(session.screen(`The app did not build. Fix this error:\n${reason}`).text));
}

/**
 * Fix it: one press asks the agent to fix the failed build. Nothing while no conversation is beside the app, or
 * while the agent works. The bar's strip and the preview's own failed cover both offer it, whichever tells the failure.
 */
export const FixButton: React.FC<{ appId: string; reason?: string; offline: boolean; running: boolean }> = ({ appId, reason, offline, running }) => {
	const docs = getDocs();
	const sessionId = useSyncExternalStore(
		(listener) => docs?.subscribe(listener) ?? (() => undefined),
		() => (docs ? sessionBeside(docs.getState(), appId) : undefined)
	);
	const [asking, setAsking] = useState(false);
	if (!sessionId || running) return null;
	const fix = (): void => {
		setAsking(true);
		// a conversation that does not load leaves the button to press again
		void askToFix(sessionId, reason ?? '')
			.catch((err) => console.log('[BuilderPreviewBar] could not ask for the fix', err))
			.finally(() => setAsking(false));
	};
	return (
		<Button variant="primary" small disabled={offline || asking} onClick={(e) => e.detail < 2 && fix()}>
			Fix it
		</Button>
	);
};

export interface BuilderPreviewBarProps {
	host: IAppBuilderHost;
	/** The app's id, to find the conversation beside it. */
	appId: string;
	name: string;
	/** The connection dropped: the app stays, and nothing that needs the server can be pressed. */
	offline: boolean;
	frame: PreviewFrame;
	onFrame: (frame: PreviewFrame) => void;
	/** The first version is not up yet: its cover says how it goes, and there is nothing to size, refresh or publish. */
	firstBuild: boolean;
	/** The files hold changes the app on screen does not run yet. */
	unbuilt: boolean;
	/** The agent works in the conversation beside the app, so its files may be half written. */
	running: boolean;
	/** Changes wait for the person and no version of the app is on screen. */
	awaiting: boolean;
	/** The bar's strip tells a failed build (failureShownBy); false while the preview's own cover tells it. */
	tellsFailure: boolean;
	/** The publish screen is over the app. */
	publishing: boolean;
	/** A publish is on its way: its screen stays until it ends. */
	publishBusy: boolean;
	onPublishing: (open: boolean) => void;
	/** Closes the app. */
	onClose: () => void;
}

export const BuilderPreviewBar: React.FC<BuilderPreviewBarProps> = ({ host, appId, name, offline, frame, onFrame, firstBuild, unbuilt, running, awaiting, tellsFailure, publishing, publishBusy, onPublishing, onClose }) => {
	const [watch, setWatch] = useState<WatchStatus | null>(null);
	const [refreshing, setRefreshing] = useState(false);
	useEffect(
		() =>
			host.subscribeWatch?.((status) => {
				setWatch(status);
				// not idle: a refresh may say so itself, before its build starts
				if (status.state === 'ok' || status.state === 'error' || status.state === 'held') setRefreshing(false);
			}),
		[host]
	);
	useEffect(() => {
		if (!refreshing) return;
		const timer = setTimeout(() => setRefreshing(false), REFRESH_LIMIT_MS);
		return () => clearTimeout(timer);
	}, [refreshing]);
	const [details, setDetails] = useState(false);
	const publishRef = useRef<HTMLSpanElement>(null);
	const hasChat = useStageHasChat();
	// publishing packs the files as they are now, which until the build is up are not what the person sees
	const pending = unbuilt || watch?.state === 'held';
	const notShown = pending || (!!watch && watch.state !== 'ok' && watch.state !== 'idle');
	const onView = useContext(PreviewPlace) === 'shown';
	const waits = running ? 'Making changes' : awaiting ? 'Ready to run' : 'Showing the previous version';

	const status = offline ? 'Reconnecting…' : firstBuild ? undefined : pending ? waits : refreshing ? 'Refreshing…' : watch && STATUS_TEXT[watch.state];
	// a reload also approves the changes that wait, so while some do, Refresh says so; not while the agent still writes them
	const runs = pending && !running;
	const refreshLabel = runs ? 'Run changes' : 'Refresh the app';
	const refresh = (): void => {
		if (!pending) setRefreshing(true);
		host.reloadPreview?.();
	};
	const otherFrame: PreviewFrame = frame === 'fill' ? 'phone' : 'fill';
	const frameLabel = otherFrame === 'phone' ? 'Switch to phone view' : 'Switch to desktop view';

	return (
		<>
			<style>{CSS}</style>
			<div data-rr-stage-bar="" style={styles.bar}>
				<StageTabs title={name} titleStyle={styles.name} status={status ?? ''} />
				<span style={styles.spacer} />
				{/* it stands where Publish was: the second click of a double click is not for it */}
				{publishing ? (
					<span className="rr-bar-publish" style={styles.publish}>
						<Button variant="primary" disabled={publishBusy} title={publishBusy ? 'Publishing the app' : undefined} onClick={(e) => e.detail < 2 && onPublishing(false)}>
							<span key="back" className="rr-bar-swap">
								<ArrowLeft size={15} className="rr-bar-back" />
								Back to app
							</span>
						</Button>
					</span>
				) : firstBuild ? null : (
					<>
						{/* like Expand beside it, its icon is what a press gives */}
						<Button variant="ghost" small iconOnly title={frameLabel} ariaLabel={frameLabel} onClick={() => onFrame(otherFrame)}>
							{otherFrame === 'phone' ? <Smartphone size={14} /> : <Monitor size={14} />}
						</Button>
						{host.reloadPreview && (
							<Button variant={runs ? 'primary' : 'ghost'} small iconOnly={!runs} disabled={offline || (pending && running)} title={runs ? 'Run the latest changes' : refreshLabel} ariaLabel={refreshLabel} onClick={(e) => e.detail < 2 && refresh()}>
								<RefreshCw size={14} className={refreshing && !pending ? 'rr-bar-refreshing' : undefined} />
								{runs && refreshLabel}
							</Button>
						)}
						<span ref={publishRef} className="rr-bar-publish" style={styles.publish}>
							{/* the first time Publish can be pressed, a one-time hint says what it gives; not for an app off the stage, whose bar is not drawn */}
							<FirstHint id="publish" anchor={publishRef} reached={!notShown && !offline && onView} />
							<Button variant="primary" disabled={notShown || offline} title={pending ? 'Run the latest changes first' : notShown ? 'Publish once the app is running' : undefined} onClick={() => onPublishing(true)}>
								<span key="publish" className="rr-bar-swap">
									<Rocket size={15} className="rr-bar-rocket" />
									Publish
								</span>
							</Button>
						</span>
					</>
				)}
				{hasChat && <ExpandButton />}
				{!hasChat && !firstBuild && (
					<Button variant="secondary" small onClick={() => chatAbout(name)}>
						Start a chat
					</Button>
				)}
				<StageClose name={name} onClose={onClose} />
			</div>
			{watch?.state === 'error' && tellsFailure && !publishing && (
				<div style={styles.failed}>
					<div style={styles.failedLine}>
						<span role="alert">{BUILD_FAILED}</span>
						<FixButton appId={appId} reason={watch.reason} offline={offline} running={running} />
					</div>
					{watch.reason && (
						<Disclosure summary="Details" open={details} onToggle={setDetails}>
							<div style={styles.reason}>{watch.reason}</div>
						</Disclosure>
					)}
				</div>
			)}
		</>
	);
};
