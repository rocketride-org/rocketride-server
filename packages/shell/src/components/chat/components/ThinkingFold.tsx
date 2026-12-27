// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ThinkingFold — a turn's working rows in the transcript look, folded under one
 * Disclosure line: "Thinking for 12s · 4 steps" while the turn runs (open, the
 * current step spinning, only the last few steps shown) and "Thought for 38s ·
 * 6 steps" once it is done (closed). The 1s tick lives here, so only this line
 * draws again each second.
 */

import React, { useEffect, useId, useState, type CSSProperties } from 'react';
import { Loader2 } from 'lucide-react';
import type { ChatMessage } from '../types';
import { Disclosure } from '../../disclosure/Disclosure';
import { Button } from '../../button/Button';
import { foldEntries, foldSummary, lastSteps, type FoldEntry } from './foldThinking';

/** How many steps a live group shows before "N earlier". */
const LIVE_STEPS = 5;

/** Id of the injected spin rule; inserted once per document. */
const SPIN_ID = 'rr-chat-spin-kf';

/** Injects the spinner's keyframe once (a no-op outside the DOM); reduced motion keeps the icon still. */
function injectSpin(): void {
	if (typeof document === 'undefined' || document.getElementById(SPIN_ID)) return;
	const el = document.createElement('style');
	el.id = SPIN_ID;
	el.textContent = '@keyframes rr-chat-spin{to{transform:rotate(360deg)}}.rr-chat-spin{animation:rr-chat-spin 1s linear infinite}@media (prefers-reduced-motion:reduce){.rr-chat-spin{animation:none}}';
	document.head.appendChild(el);
}

// Module scope, like TypingIndicator: render stays pure and the first frame already spins.
injectSpin();

const styles = {
	fold: {
		marginBottom: 8,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	// The thin guide line the steps hang off, under the chevron.
	steps: {
		marginLeft: -12,
		paddingLeft: 12,
		borderLeft: '1px solid var(--rr-border)',
		display: 'flex',
		flexDirection: 'column',
		gap: 4,
		paddingTop: 2,
		paddingBottom: 2,
	} as CSSProperties,

	step: {
		display: 'flex',
		alignItems: 'center',
		gap: 6,
		fontSize: 14,
		lineHeight: 1.5,
		color: 'var(--rr-text-secondary)',
		overflowWrap: 'anywhere',
	} as CSSProperties,

	note: {
		fontSize: 13,
		lineHeight: 1.5,
		color: 'var(--rr-text-caption)',
		display: '-webkit-box',
		WebkitLineClamp: 2,
		WebkitBoxOrient: 'vertical',
		overflow: 'hidden',
		whiteSpace: 'pre-wrap',
	} as CSSProperties,

	spin: {
		flexShrink: 0,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

/** Ticks once a second while `active`, for the live header. */
function useNow(active: boolean): number {
	const [now, setNow] = useState(() => Date.now());
	useEffect(() => {
		if (!active) return;
		setNow(Date.now());
		const timer = setInterval(() => setNow(Date.now()), 1000);
		return () => clearInterval(timer);
	}, [active]);
	return now;
}

/** One line in the open group; the current step spins. */
const Entry: React.FC<{ entry: FoldEntry; spinning: boolean }> = ({ entry, spinning }) => (
	<div style={entry.kind === 'step' || spinning ? styles.step : styles.note}>
		{spinning && <Loader2 size={12} className="rr-chat-spin" style={styles.spin} aria-hidden="true" />}
		<span style={entry.kind === 'note' && spinning ? styles.note : undefined}>{entry.text}</span>
	</div>
);

export interface ThinkingFoldProps {
	/** The group's rows (thinking and step status rows). */
	messages: readonly ChatMessage[];
	/** The row that ended the group; its `elapsedMs` is the finished header's time. */
	closing?: ChatMessage;
	/** Whether the turn is still running. */
	live: boolean;
	/** Whether the turn waits on the user; nothing spins then. */
	waiting?: boolean;
	/** When the running turn began (epoch ms), for the live time. */
	startedAt?: number;
}

/**
 * Renders a turn's folded working rows.
 *
 * @param props - {@link ThinkingFoldProps}.
 * @returns The fold.
 */
export const ThinkingFold: React.FC<ThinkingFoldProps> = ({ messages, closing, live, waiting, startedAt }) => {
	const id = useId();
	// A toggle holds only for the state it was made in: the group opens when a turn starts and closes when it ends.
	const [toggled, setToggled] = useState<{ open: boolean; live: boolean } | null>(null);
	const [showAll, setShowAll] = useState(false);
	const now = useNow(live && startedAt !== undefined);
	const open = toggled && toggled.live === live ? toggled.open : live;

	const { entries, steps } = foldEntries(messages);
	const ms = live ? (startedAt === undefined ? undefined : Math.max(0, now - startedAt)) : closing?.elapsedMs;
	const { shown, earlier } = live && !showAll ? lastSteps(entries, LIVE_STEPS) : { shown: entries, earlier: 0 };
	const spinAt = live && !waiting ? shown.length - 1 : -1;

	return (
		<Disclosure id={`rr-fold${id.replace(/:/g, '')}`} summary={foldSummary({ live, steps, ms })} open={open} onToggle={(next) => setToggled({ open: next, live })} style={styles.fold}>
			<div style={styles.steps}>
				{earlier > 0 && (
					<div>
						<Button variant="ghost" small onClick={() => setShowAll(true)}>
							{`${earlier} earlier`}
						</Button>
					</div>
				)}
				{shown.map((entry, i) => (
					<Entry key={entry.id} entry={entry} spinning={i === spinAt} />
				))}
			</div>
		</Disclosure>
	);
};
