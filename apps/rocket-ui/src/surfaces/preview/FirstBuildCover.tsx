// =============================================================================
// FIRST BUILD COVER — the agent at work, over an app that is not written yet
// =============================================================================
//
// A new app opens as the scaffold's starter page, written for developers. On
// Builder's stage this covers it until the agent's first version runs: the
// planet flying, the turn's real steps, and how long it has been. Something
// always moves while the agent works, and nothing does once it stops.
// =============================================================================

import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { CSSProperties } from 'react';
import { Button, EASE } from 'shell';
import type { ChatMessage } from 'shell';
import type { IAppBuilderHost, WatchStatus } from 'shared/tools/appdev';
import { AgentMascot } from 'shared/tools/agent/AgentMascot';
import { AgentSession } from 'shared/modules/agent/agent';
import type { AgentMascotState } from 'shared/modules/agent/agentStatus';
import { getDocs } from '../../docs';
import { getWorkspaceVfs } from '../workspace/vfs/workspace';
import { sessionBeside } from '../mode/stagePlace';
import { useStageHasChat } from '../mode/builderStage';
import { chatAbout } from '../start/chatAbout';
import { buildingTitle, buildSteps, firstBuildView, STARTER_MARK } from './firstBuild';
import { HELD_MESSAGE } from './session/devSession';
import type { BuildStep, FirstBuildView } from './firstBuild';

// =============================================================================
// STATE
// =============================================================================

const NO_MESSAGES: readonly ChatMessage[] = [];
const nothing = (): undefined => undefined;
const noSubscribe = () => nothing;

/** The conversation this app is beside, live; idle while there is none. */
function useBuildingChat(on: boolean, appId: string) {
	const docs = getDocs();
	const sessionId = useSyncExternalStore(
		(listener) => docs?.subscribe(listener) ?? nothing,
		() => (on && docs ? sessionBeside(docs.getState(), appId) : undefined)
	);
	const [controller, setController] = useState<AgentSession['chat']>();
	const [unloaded, setUnloaded] = useState(false);
	useEffect(() => {
		setController(undefined);
		setUnloaded(false);
		if (!sessionId) return;
		let live = true;
		AgentSession.getSession(sessionId).then(
			(loaded) => live && setController(loaded.chat),
			() => live && setUnloaded(true)
		);
		return () => {
			live = false;
		};
	}, [sessionId]);
	const chat = useSyncExternalStore(controller?.subscribe ?? noSubscribe, controller?.snapshot ?? nothing);
	return {
		messages: chat?.messages ?? NO_MESSAGES,
		running: !!chat && chat.phase !== 'idle',
		asking: !!chat && chat.asks.length > 0,
		unread: !!sessionId && !chat,
		unloaded,
		startedAt: chat?.startedAt,
	};
}

export interface FirstBuild {
	/** What covers the app; null shows it. */
	view: FirstBuildView | null;
	steps: BuildStep[];
	startedAt?: number;
	/** What runs, or is about to, is not the starter page, so the person may look at it early. */
	canShow: boolean;
	/** The first version came up while its building was watched; not when the person asked to see the app early. */
	finished: boolean;
	/** Shows the app now, whatever it is. */
	show(): void;
	/** Runs the agent's version, the person's own approval: it stays covered until that is up. */
	run(): void;
}

/**
 * Follows an app from its starter page to its first version. An app that was already written when it opened is
 * never covered, and one that was shown is not covered again.
 *
 * @param on - Builder's stage is on; elsewhere the starter page speaks to its reader.
 * @param unbuilt - The files hold changes the preview does not run yet.
 */
export function useFirstBuild(on: boolean, appId: string, folder: string | undefined, host: IAppBuilderHost | null, unbuilt: boolean): FirstBuild {
	const chat = useBuildingChat(on, appId);
	const [starter, setStarter] = useState(false);
	// true from the starter page until the app is shown
	const [covered, setCovered] = useState(false);
	const shown = useRef(false);
	const [ran, setRan] = useState(false);
	const [watch, setWatch] = useState<WatchStatus['state']>('idle');

	useEffect(() => host?.subscribeWatch?.((status) => setWatch(status.state)), [host]);

	useEffect(() => {
		if (!on || !folder) return;
		let live = true;
		const vfs = getWorkspaceVfs();
		let latest = 0;
		const read = (): void => {
			const mine = ++latest;
			void vfs
				.read(`apps/${folder}/src/App.tsx`)
				.then((text) => {
					// a read that a newer one overtook holds the older file
					if (!live || mine !== latest) return;
					const is = String(text).includes(STARTER_MARK);
					setStarter(is);
					if (is && !shown.current) setCovered(true);
				})
				.catch(() => undefined); // no App.tsx, or unreadable mid-write: what it was stays
		};
		read();
		const off = vfs.subscribe(read);
		return () => {
			live = false;
			off();
		};
	}, [on, folder]);

	const show = (): void => {
		shown.current = true;
		setCovered(false);
	};
	const run = (): void => {
		setRan(true);
		host?.reloadPreview?.();
	};
	const view = covered ? firstBuildView({ starter, ...chat, talked: chat.messages.some((m) => m.sender === 'user'), unbuilt, ran, watch }) : null;
	const [done, setDone] = useState(false);
	const finished = on && covered && view === null;
	useEffect(() => {
		if (!finished) return;
		setDone(true);
		show();
	}, [finished]);
	return { view: on ? view : null, finished: finished || (on && done), steps: buildSteps(chat.messages, chat.running), startedAt: chat.startedAt, canShow: !starter && !unbuilt && (watch === 'ok' || (ran && watch === 'idle')), show, run };
}

// =============================================================================
// STYLES
// =============================================================================

/** How long the cover takes to give way to the app: the planet's hop, then the fade. */
const LEAVE_MS = 900;
const ORBIT = 'M18 92A82 24 0 1 1 182 92A82 24 0 1 1 18 92';

/** Loops, so a stylesheet; reduced motion keeps the steps and the clock, and stills the rest. */
const CSS = `
.rr-first{animation:rr-first-in .3s ease-out both}
@keyframes rr-first-in{from{opacity:0}}
.rr-first-leaving{animation:rr-first-out .4s ease-in ${LEAVE_MS - 400}ms both;pointer-events:none}
@keyframes rr-first-out{to{opacity:0;transform:scale(1.03)}}
.rr-first-sky{position:absolute;inset:0 0 42% 0;overflow:hidden;opacity:0;transition:opacity .6s;-webkit-mask-image:radial-gradient(closest-side,#000 40%,transparent);mask-image:radial-gradient(closest-side,#000 40%,transparent)}
.rr-first-flying .rr-first-sky{opacity:1}
.rr-first-stars{position:absolute;top:0;bottom:0;left:0;width:200%;animation:rr-first-drift 26s linear infinite}
.rr-first-stars.near{animation-duration:11s}
@keyframes rr-first-drift{to{transform:translateX(-50%)}}
.rr-first-float{animation:rr-first-float 4.4s ease-in-out infinite}
@keyframes rr-first-float{0%,100%{transform:translateY(-4px)}50%{transform:translateY(4px)}}
.rr-first-moon{offset-path:path('${ORBIT}');offset-rotate:0deg;animation:rr-first-orbit 3.6s linear infinite}
.rr-first-moon.t1{animation-delay:-3.51s;opacity:.45}.rr-first-moon.t2{animation-delay:-3.43s;opacity:.2}
@keyframes rr-first-orbit{from{offset-distance:0%}to{offset-distance:100%}}
.rr-first-behind{animation:rr-first-behind 3.6s linear infinite}
@keyframes rr-first-behind{0%,12%{opacity:1}17%,33%{opacity:0}38%,100%{opacity:1}}
.rr-first-pulse{animation:rr-first-pulse 1.1s ease-out both}
@keyframes rr-first-pulse{from{transform:scale(.55);opacity:.55}to{transform:scale(1.5);opacity:0}}
.rr-first-step{animation:rr-first-step .36s ${EASE} both}
@keyframes rr-first-step{from{opacity:0;transform:translateY(12px)}}
.rr-first-now{background:linear-gradient(90deg,var(--rr-text-secondary) 35%,var(--rr-text-primary) 50%,var(--rr-text-secondary) 65%) 0 0/300% 100%;-webkit-background-clip:text;background-clip:text;color:transparent;animation:rr-first-shine 2.2s linear infinite}
@keyframes rr-first-shine{from{background-position:100% 0}to{background-position:0 0}}
.rr-first-tick{stroke-dasharray:16;animation:rr-first-tick .3s ease-out both}
@keyframes rr-first-tick{from{stroke-dashoffset:16}to{stroke-dashoffset:0}}
.rr-first-spin{animation:rr-first-spin .9s linear infinite}
@keyframes rr-first-spin{to{transform:rotate(360deg)}}
@media (prefers-reduced-motion:reduce){.rr-first,.rr-first *{animation:none!important}.rr-first-moon.t1,.rr-first-moon.t2,.rr-first-pulse{display:none}.rr-first-now{color:var(--rr-text-primary);background:none}}
`;

/** One tile of stars, drawn twice side by side so the drift never shows a seam. */
const STARS: Record<'far' | 'near', readonly (readonly [x: number, y: number])[]> = {
	far: [
		[4, 18],
		[11, 64],
		[19, 36],
		[27, 82],
		[34, 12],
		[42, 55],
		[51, 28],
		[59, 74],
		[66, 44],
		[74, 90],
		[83, 20],
		[92, 60],
	],
	near: [
		[8, 40],
		[25, 22],
		[39, 78],
		[57, 10],
		[70, 66],
		[88, 34],
	],
};

const styles = {
	root: { position: 'absolute', top: 0, right: 0, bottom: 0, left: 0, zIndex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 22, padding: 24, overflow: 'hidden', background: 'var(--rr-bg-default)', color: 'var(--rr-text-primary)' },
	planet: { position: 'relative', width: 200, height: 184, flexShrink: 0 },
	mascot: { position: 'absolute', left: 36, top: 28 },
	orbit: { position: 'absolute', inset: 0, overflow: 'visible', transform: 'rotate(-12deg)', transformOrigin: '100px 92px' },
	pulse: { position: 'absolute', left: 36, top: 28, width: 128, height: 128, borderRadius: '50%', border: '1.5px solid var(--rr-accent)' },
	words: { position: 'relative', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6, maxWidth: 380, textAlign: 'center' },
	title: { fontSize: 20, fontWeight: 600, lineHeight: 1.3, overflowWrap: 'anywhere' },
	text: { fontSize: 14, lineHeight: 1.5, color: 'var(--rr-text-secondary)' },
	// room for three steps from the start, so nothing jumps as they arrive
	steps: { position: 'relative', height: 78, width: 300, maxWidth: '100%', margin: 0, padding: 0, listStyle: 'none', display: 'flex', flexDirection: 'column', justifyContent: 'flex-start', gap: 6 },
	step: { display: 'flex', alignItems: 'center', gap: 10, height: 22, fontSize: 14, color: 'var(--rr-text-secondary)' },
	stepText: { minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
	actions: { position: 'relative', display: 'flex', alignItems: 'center', gap: 8, minHeight: 28 },
	clock: { fontSize: 12.5, color: 'var(--rr-text-secondary)', fontVariantNumeric: 'tabular-nums' },
} satisfies Record<string, CSSProperties>;

// =============================================================================
// COMPONENT
// =============================================================================

const COPY: Record<FirstBuildView, { title: (name: string) => string; text?: string; mascot: AgentMascotState }> = {
	working: { title: buildingTitle, mascot: 'thinking' },
	'needs-you': { title: () => 'Waiting for your OK', text: 'Answer in the chat and the agent carries on.', mascot: 'needs-you' },
	held: { title: (name) => `${name} is ready to run`, text: HELD_MESSAGE, mascot: 'ready' },
	failed: { title: (name) => `${name} didn't start`, text: 'Ask the agent to fix it in the chat.', mascot: 'stuck' },
	stopped: { title: () => 'Nothing to show yet', text: 'The agent stopped before the first version. Tell it to carry on in the chat.', mascot: 'idle' },
	empty: { title: (name) => `${name} is empty`, text: 'Tell the agent what to build.', mascot: 'ready' },
	unread: { title: (name) => name, mascot: 'ready' },
	unloaded: { title: () => "The chat didn't load", text: 'Reload the page to try again.', mascot: 'stuck' },
};

const Stars: React.FC<{ layer: 'far' | 'near' }> = ({ layer }) => <div className={`rr-first-stars ${layer}`}>{[0, 50].flatMap((tile) => STARS[layer].map(([x, y]) => <span key={`${tile}-${x}`} style={{ position: 'absolute', left: `${tile + x / 2}%`, top: `${y}%`, width: layer === 'near' ? 3 : 2, height: layer === 'near' ? 3 : 2, borderRadius: '50%', background: 'var(--rr-text-secondary)', opacity: layer === 'near' ? 0.55 : 0.35 }} />))}</div>;

/** How long the turn has run, ticking. */
const Clock: React.FC<{ since: number }> = ({ since }) => {
	const [now, setNow] = useState(Date.now);
	useEffect(() => {
		const timer = setInterval(() => setNow(Date.now()), 1000);
		return () => clearInterval(timer);
	}, []);
	const seconds = Math.max(0, Math.floor((now - since) / 1000));
	return <span style={styles.clock}>{seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, '0')}s`}</span>;
};

export interface FirstBuildCoverProps {
	build: FirstBuild;
	name: string;
}

export const FirstBuildCover: React.FC<FirstBuildCoverProps> = ({ build, name }) => {
	// step: when the app takes over, the last view stays for the planet's hop and the fade
	const [last, setLast] = useState(build.view);
	if (build.view && build.view !== last) setLast(build.view);
	useEffect(() => {
		if (build.view || !last) return;
		const timer = setTimeout(() => setLast(null), LEAVE_MS);
		return () => clearTimeout(timer);
	}, [build.view, last]);

	const hasChat = useStageHasChat();
	const view = build.view ?? (build.finished ? last : null);
	if (!view) return null;
	const leaving = !build.view;
	const working = view === 'working' && !leaving;
	const steps = build.steps.slice(-3);
	const newest = build.steps[build.steps.length - 1];
	const copy = COPY[view];
	const alone = !hasChat && !leaving;
	return (
		<div className={`rr-first${working ? ' rr-first-flying' : ''}${leaving ? ' rr-first-leaving' : ''}`} style={styles.root} data-first-build={leaving ? 'leaving' : view}>
			<style>{CSS}</style>
			<div className="rr-first-sky" aria-hidden="true">
				<Stars layer="far" />
				<Stars layer="near" />
			</div>
			<div style={styles.planet} aria-hidden="true">
				{working && newest && <span key={newest.id} className="rr-first-pulse" style={styles.pulse} />}
				<div className={working ? 'rr-first-float' : undefined} style={{ position: 'absolute', inset: 0 }}>
					<div style={styles.mascot}>
						<AgentMascot size={128} state={leaving ? 'done' : copy.mascot} />
					</div>
					{working && (
						<svg width="200" height="184" style={styles.orbit}>
							<path d={ORBIT} fill="none" stroke="var(--rr-border)" strokeDasharray="2 6" strokeLinecap="round" />
							<g className="rr-first-behind" fill="var(--rr-accent)">
								<circle className="rr-first-moon" r="5" />
								<circle className="rr-first-moon t1" r="4" />
								<circle className="rr-first-moon t2" r="3" />
							</g>
						</svg>
					)}
				</div>
			</div>
			<div style={styles.words} role="status">
				<span style={styles.title}>{leaving ? `${name} is ready` : copy.title(name)}</span>
				{copy.text && !leaving && <span style={styles.text}>{alone && view !== 'held' ? 'Start a chat and tell the agent what to build.' : copy.text}</span>}
			</div>
			{view === 'working' && (
				<ol style={styles.steps}>
					{steps.length === 0 && (
						<li style={styles.step}>
							<Spinner />
							<span className="rr-first-now" style={styles.stepText}>
								Getting started
							</span>
						</li>
					)}
					{steps.map((step) => {
						const now = step === newest && !leaving;
						return (
							<li key={step.id} className="rr-first-step" style={styles.step}>
								{now ? <Spinner /> : <Tick />}
								<span className={now ? 'rr-first-now' : undefined} style={styles.stepText} title={step.text}>
									{leaving && step.id === -1 ? 'Started the app' : step.text}
								</span>
							</li>
						);
					})}
				</ol>
			)}
			{/* there while leaving too, so the planet does not drop as it goes */}
			<div style={styles.actions}>
				{working && build.startedAt !== undefined && <Clock since={build.startedAt} />}
				{view === 'held' && !leaving && (
					<Button variant="primary" small onClick={build.run}>
						Approve and run
					</Button>
				)}
				{alone && (
					<Button variant="primary" small onClick={() => chatAbout(name)}>
						Start a chat
					</Button>
				)}
				{(view === 'empty' || view === 'stopped' || view === 'unloaded') && !leaving && (
					<Button variant="ghost" small onClick={build.show}>
						Show it anyway
					</Button>
				)}
				{working && build.canShow && (
					<Button variant="ghost" small onClick={build.show}>
						Show it now
					</Button>
				)}
			</div>
		</div>
	);
};

const Spinner: React.FC = () => (
	<svg className="rr-first-spin" width="14" height="14" viewBox="0 0 14 14" fill="none" strokeWidth="2" strokeLinecap="round" style={{ flexShrink: 0 }} aria-hidden="true">
		<circle cx="7" cy="7" r="5.5" stroke="var(--rr-border)" />
		<path d="M7 1.5A5.5 5.5 0 0 1 12.5 7" stroke="var(--rr-accent)" />
	</svg>
);

const Tick: React.FC = () => (
	<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="var(--rr-color-success)" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ flexShrink: 0 }} aria-hidden="true">
		<path className="rr-first-tick" d="M2.5 7.5L5.5 10.5L11.5 3.5" />
	</svg>
);
