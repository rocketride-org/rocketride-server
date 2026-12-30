// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Publish on Builder's stage, over the app: one press uploads the app and waits for its server build, then
 * the person chooses who can open it and confirms. Nothing is published before that confirmation. The run
 * belongs to this panel: closing it ends the wait, and the uploaded version stays in the version history.
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Check, LoaderCircle } from 'lucide-react';
import { Button, Disclosure } from 'shell';
import { PublishConfirmDialog, PublishToDialog } from 'shared/components/deploy';
import type { IAppBuilderHost, RungPin } from 'shared/tools/appdev';
import { PublisherMascot } from './PublisherMascot';
import type { PublisherPose } from './PublisherMascot';

/** How often the build's state is asked for, beside the server's own events: one may be lost in a dropped connection. */
const POLL_MS = 5_000;
/** How long the panel waits for the server build. */
const BUILD_LIMIT_MS = 15 * 60_000;

const STEPS = ['Uploading', 'Building', 'Going live'];

/** Where the run is. `choosing`: the version is built, and nobody has it until the person says who. */
type Phase = 'idle' | 'uploading' | 'building' | 'failed' | 'late' | 'choosing' | 'publishing' | 'live';

/** The step each phase is at; the ones before it are done. Without one, the steps are not shown. */
const STEP_OF: Partial<Record<Phase, number>> = { idle: 0, uploading: 0, building: 1, choosing: 2, publishing: 2, live: 3 };

const POSE_OF: Record<Phase, PublisherPose> = { idle: 'ready', uploading: 'writing', building: 'writing', choosing: 'asking', publishing: 'writing', live: 'published', failed: 'stuck', late: 'waiting' };

/** Someone the version can be published to. */
interface Audience {
	/** What the publish takes. */
	target: string;
	/** Its row in the dialog. */
	row: string;
	/** Its name in a sentence. */
	name: string;
	/** Who can open the app then. */
	means: string;
}

const CSS = `
.rr-publish-turn { animation: rr-publish-turn .9s linear infinite; }
@keyframes rr-publish-turn { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .rr-publish-turn { animation: none; } }
.rr-publish-actions { display: flex; flex-wrap: wrap; gap: 8px; width: 100%; max-width: 340px; justify-content: center; }
.rr-publish-actions > * { flex: 1 1 0; }
.rr-publish-actions > :only-child { flex: 0 1 auto; }
@container (max-width: 359px) { .rr-publish-actions { flex-direction: column; } .rr-publish-actions > *, .rr-publish-actions > :only-child { flex: none; } }
`;

const styles: Record<string, CSSProperties> = {
	root: { position: 'absolute', inset: 0, overflowY: 'auto', display: 'flex', containerType: 'inline-size', background: 'var(--rr-bg-default)', color: 'var(--rr-text-primary)' },
	// auto margins center it and, unlike centering the parent, leave its top reachable when it is taller;
	// as tall as its first phase, so the planet and the title stay where they are from one phase to the next
	panel: { margin: 'auto', width: 420, maxWidth: '100%', minHeight: 398, padding: 24, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 20, textAlign: 'center' },
	words: { display: 'flex', flexDirection: 'column', gap: 6, maxWidth: 340 },
	title: { fontSize: 20, fontWeight: 600, lineHeight: 1.3, overflowWrap: 'anywhere' },
	text: { fontSize: 14, lineHeight: 1.5, color: 'var(--rr-text-secondary)' },
	error: { maxWidth: 340, fontSize: 13, lineHeight: 1.5, overflowWrap: 'anywhere', color: 'var(--rr-color-error)' },
	steps: { width: '100%', maxWidth: 340, margin: 0, padding: 0, listStyle: 'none', display: 'flex' },
	step: { position: 'relative', flex: '1 1 0', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6, fontSize: 13, lineHeight: 1.4 },
	mark: { width: 20, height: 20, display: 'flex', alignItems: 'center', justifyContent: 'center', borderRadius: '50%', borderWidth: 1, borderStyle: 'solid', borderColor: 'var(--rr-border-input)' },
	// from the mark before to this one
	line: { position: 'absolute', top: 9.5, right: 'calc(50% + 16px)', width: 'calc(100% - 32px)', height: 1 },
	log: { margin: 0, maxHeight: 240, overflowY: 'auto', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontFamily: 'var(--rr-font-mono, Consolas, monospace)', fontSize: 11.5, lineHeight: 1.5, color: 'var(--rr-text-secondary)' },
	wide: { width: '100%', maxWidth: 340, textAlign: 'left' },
};

const messageOf = (err: unknown): string => (err instanceof Error ? err.message : String(err));

/**
 * Hears the server's builds from before the upload, so a build that ends before the upload's reply is not missed.
 *
 * @returns `ended`, which waits for one version's build ('late' when it outlasts the limit or `live` says stop),
 *   and `stop`, which ends the listening.
 */
function listenToBuilds(host: IAppBuilderHost, live: () => boolean) {
	const results = new Map<number, 'ok' | 'failed'>();
	let wake: () => void = () => undefined;
	const stop = host.subscribeBuildStatus?.(({ version, status }) => {
		if (version === undefined || (status !== '' && status !== 'failed')) return;
		results.set(version, status === '' ? 'ok' : 'failed');
		wake();
	});
	return {
		stop: () => stop?.(),
		ended: async (version: number): Promise<'ok' | 'failed' | 'late'> => {
			const deadline = Date.now() + BUILD_LIMIT_MS;
			while (live() && Date.now() < deadline) {
				const word = results.get(version);
				if (word) return word;
				// not awaited: a request that never answers must not hold the wait past its limit
				void host.listVersions?.().then(
					(rows) => {
						const status = rows.find((row) => row.registryVersion === version)?.buildStatus;
						if (status !== 'ok' && status !== 'failed') return;
						results.set(version, status);
						wake();
					},
					() => undefined
				);
				await new Promise<void>((resolve) => {
					const timer = setTimeout(resolve, POLL_MS);
					wake = () => {
						clearTimeout(timer);
						resolve();
					};
				});
			}
			return 'late';
		},
	};
}

export interface PublishPanelProps {
	host: IAppBuilderHost;
	name: string;
	/** The organization's name, for the audience of all its members. */
	orgName?: string;
	/** The name the published app is opened by; '' while the organization has none. */
	registryId: string;
	/** The connection dropped: nothing that needs the server can be pressed. */
	offline: boolean;
	/** Uploads the app as its next version; the version the server's reply names. */
	upload: () => Promise<number | undefined>;
	/** A run is on its way, or it ended. */
	onBusy: (busy: boolean) => void;
	/** Opens every version of the app, in place of this panel. */
	onHistory: () => void;
}

export const PublishPanel: React.FC<PublishPanelProps> = ({ host, name, orgName, registryId, offline, upload, onBusy, onHistory }) => {
	const [phase, setPhase] = useState<Phase>('idle');
	const [version, setVersion] = useState<number | null>(null);
	const [error, setError] = useState('');
	const [picking, setPicking] = useState(false);
	const [audiences, setAudiences] = useState<Audience[]>([]);
	const [chosen, setChosen] = useState<Audience | null>(null);
	/** Who has which version now; null while unknown. */
	const [pins, setPins] = useState<RungPin[] | null>(null);
	const [logOpen, setLogOpen] = useState(false);
	const [log, setLog] = useState<string | null>(null);
	const rootRef = useRef<HTMLDivElement | null>(null);

	const live = useRef(true);
	useEffect(() => {
		live.current = true;
		return () => {
			live.current = false;
		};
	}, []);

	const busy = phase === 'uploading' || phase === 'building' || phase === 'publishing';
	useEffect(() => {
		onBusy(busy);
		return () => onBusy(false);
	}, [busy, onBusy]);

	/** Opens the audiences, with what each has now. */
	const choose = useCallback(async (): Promise<void> => {
		setPins(null);
		const [teams, org, where] = await Promise.all([
			(host.listTeams?.() ?? Promise.resolve([])).catch(() => []),
			(host.orgTarget?.() ?? Promise.resolve('')).catch(() => ''),
			(host.getWhereLive?.() ?? Promise.resolve(null)).catch(() => null),
		]);
		if (!live.current) return;
		const everyone = orgName ? `everyone at ${orgName}` : 'everyone in your organization';
		const Everyone = `E${everyone.slice(1)}`;
		setPins(where);
		// the store has its own review, in the version history
		setAudiences([
			{ target: '@me', row: 'Only me', name: 'you', means: 'Only you can open it.' },
			...teams.map((team) => ({ target: team.audience, row: team.name, name: team.name, means: `Everyone on ${team.name} can open it.` })),
			...(org ? [{ target: org, row: Everyone, name: everyone, means: `${Everyone} can open it.` }] : []),
		]);
		// behind another conversation an open dialog would hold the keyboard unseen: the button opens it then
		if (rootRef.current && getComputedStyle(rootRef.current).visibility === 'visible') setPicking(true);
	}, [host, orgName]);

	const run = async (): Promise<void> => {
		setError('');
		setVersion(null);
		setLog(null);
		setLogOpen(false);
		setPhase('uploading');
		const builds = listenToBuilds(host, () => live.current);
		try {
			const uploaded = await upload();
			if (!live.current) return;
			if (uploaded === undefined) throw new Error('The app was uploaded, but the server did not say which version it is. Publish it from Version history.');
			setVersion(uploaded);
			setPhase('building');
			const result = await builds.ended(uploaded);
			if (!live.current) return;
			if (result !== 'ok') return setPhase(result);
			setPhase('choosing');
			await choose();
		} catch (err) {
			if (!live.current) return;
			setError(messageOf(err));
			setPhase('idle');
		} finally {
			builds.stop();
		}
	};

	const publish = async (to: Audience, built: number): Promise<void> => {
		setPicking(false);
		setError('');
		setPhase('publishing');
		try {
			if (!host.publish) throw new Error('This server cannot publish apps.');
			await host.publish(built, to.target);
			if (live.current) setPhase('live');
		} catch (err) {
			if (!live.current) return;
			setError(messageOf(err));
			setChosen(null);
			setPhase('choosing');
		}
	};

	const toggleLog = (open: boolean): void => {
		setLogOpen(open);
		if (!open || log !== null || version === null) return;
		void (host.loadBuildLog?.(version) ?? Promise.resolve(''))
			.then((text) => text || 'This version has no log.')
			.catch((err) => `The log did not load: ${messageOf(err)}`)
			.then((text) => live.current && setLog(text));
	};

	const openApp = (): void => {
		// this version by number: the person may have another of their own, which would open instead
		window.open(`${window.location.origin}/?appid=${encodeURIComponent(registryId)}&version=${version}`, '_blank', 'noopener');
	};

	const pinOf = (target: string): RungPin | undefined => pins?.find((pin) => (target === '@me' ? pin.rung === 'personal' : pin.target === target));
	const noteOf = (target: string): string => {
		if (!pins) return '';
		const pin = pinOf(target);
		return pin ? `version ${pin.registryVersion}` : 'not published yet';
	};
	/** Who gets it, and what it replaces for them. */
	const messageFor = (to: Audience, next: number): string => {
		const pin = pinOf(to.target);
		if (!pin || pin.serving === false || pin.registryVersion === next) return to.means;
		const [who, they] = to.target === '@me' ? ['You have', 'You'] : [`${to.name.charAt(0).toUpperCase()}${to.name.slice(1)} has`, 'They'];
		return `${to.means} ${who} version ${pin.registryVersion} now. ${they} get version ${next} as soon as you publish.`;
	};

	const step = STEP_OF[phase];
	const titles: Partial<Record<Phase, string>> = { failed: `${name} is not published`, late: `${name} is still building`, live: `${name} is live for ${chosen?.name ?? 'you'}` };
	return (
		<div ref={rootRef} style={styles.root}>
			<style>{CSS}</style>
			<div style={styles.panel}>
				<PublisherMascot pose={POSE_OF[phase]} />
				<div style={styles.words}>
					<div role="status" style={styles.title}>
						{titles[phase] ?? (busy ? `Publishing ${name}` : `Publish ${name}`)}
					</div>
					{phase === 'idle' && <div style={styles.text}>The app is uploaded as you see it now. Then you choose who can open it.</div>}
					{phase === 'failed' && (
						<div role="alert" style={styles.text}>
							This version did not build. The version people have now is unchanged.
						</div>
					)}
					{phase === 'late' && <div style={styles.text}>The build is taking longer than usual. When it is done, you can publish it from Version history.</div>}
				</div>
				{step !== undefined && (
					<ol style={styles.steps}>
						{STEPS.map((text, i) => {
							const now = i === step && busy;
							const done = i < step;
							return (
								<li key={text} aria-current={now ? 'step' : undefined} style={{ ...styles.step, color: done || now ? 'var(--rr-text-primary)' : 'var(--rr-text-secondary)', fontWeight: now ? 600 : 400 }}>
									{i > 0 && <span aria-hidden="true" style={{ ...styles.line, background: done || now ? 'var(--rr-text-primary)' : 'var(--rr-border-input)' }} />}
									<span style={{ ...styles.mark, ...(done ? { borderColor: 'var(--rr-text-primary)' } : now ? { borderColor: 'transparent' } : null) }}>{done ? <Check size={12} strokeWidth={2.5} aria-label="Done" /> : now ? <LoaderCircle size={20} className="rr-publish-turn" aria-hidden="true" /> : null}</span>
									{text}
								</li>
							);
						})}
					</ol>
				)}
				{phase === 'failed' && (
					<Disclosure summary="See the log" open={logOpen} onToggle={toggleLog} style={styles.wide}>
						<pre style={styles.log}>{log ?? 'Loading…'}</pre>
					</Disclosure>
				)}
				{error && (
					<div role="alert" style={styles.error}>
						{error}
					</div>
				)}
				{!busy && (
					<div className="rr-publish-actions">
						{phase === 'idle' && (
							<Button variant="primary" disabled={offline} onClick={() => void run()}>
								Publish
							</Button>
						)}
						{phase === 'choosing' && (
							<Button variant="primary" disabled={offline} onClick={() => void choose()}>
								Choose who can open it
							</Button>
						)}
						{phase === 'live' && registryId && (
							<Button variant="primary" onClick={openApp}>
								Open app
							</Button>
						)}
						<Button variant="secondary" onClick={onHistory}>
							Version history
						</Button>
					</div>
				)}
			</div>
			{picking && phase === 'choosing' && (
				<PublishToDialog
					title="Who can open it?"
					hint="They get this version once you confirm."
					targets={audiences.map(({ target, row }) => ({ id: target, label: row, note: noteOf(target) }))}
					onChoose={(id) => setChosen(audiences.find(({ target }) => target === id) ?? null)}
					onCancel={() => setPicking(false)}
				/>
			)}
			{picking && phase === 'choosing' && chosen && version !== null && (
				<PublishConfirmDialog
					title={`Publish ${name}?`}
					message={messageFor(chosen, version)}
					version={version}
					target={chosen.target}
					label={chosen.name}
					check={host.publishCheck}
					busy={offline}
					onConfirm={() => void publish(chosen, version)}
					onCancel={() => setChosen(null)}
				/>
			)}
		</div>
	);
};
