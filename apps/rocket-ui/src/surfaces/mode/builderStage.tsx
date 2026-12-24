// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Builder's document area: the conversation, and what it builds beside it.
 *
 * The split layout and every editor stay mounted and unchanged in both modes. On the stage the editors'
 * container is hidden, and two of its editors are shown again, placed with position:fixed over the slots drawn
 * here. No editor changes parent, so a mode switch reloads no preview, and Coder's tabs and splits are never
 * written.
 */

import React, { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { CSSProperties } from 'react';
import { flushSync } from 'react-dom';
import { Maximize2, Minimize2, X } from 'lucide-react';
import type { Documents, DocumentsState } from 'shell';
import { Button, commonStyles, EASE, EmptyState } from 'shell';
import { reducedMotion } from 'shared/components/catalog/catalogStyles';
import { getDocs } from '../../docs';
import { closeBeside, isAppDocument, isStageExpanded, keepBeside, setStage, setStageExpanded, stageChat, stageOf, stageViews, subscribeStageExpanded, type StageEditor, type StagePick } from './stagePlace';

/** Where an editor is placed, in viewport pixels. */
interface Rect {
	left: number;
	top: number;
	width: number;
	height: number;
}
type Lift = Record<string, Rect>;

const CHAT_WIDTH = 440;
const FRAME_RADIUS = 12;
const FLIGHT_MS = 240;

function rectOf(el: Element | null | undefined): Rect | undefined {
	if (!el) return undefined;
	const { left, top, width, height } = el.getBoundingClientRect();
	return { left, top, width, height };
}

const sameRect = (a?: Rect, b?: Rect): boolean => a === b || (!!a && !!b && a.left === b.left && a.top === b.top && a.width === b.width && a.height === b.height);

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	stage: {
		position: 'absolute',
		top: 0,
		right: 0,
		bottom: 0,
		left: 0,
		visibility: 'visible',
		display: 'flex',
		background: 'var(--rr-bg-default)',
	} as CSSProperties,
	chatBeside: { width: CHAT_WIDTH, flexShrink: 0 } as CSSProperties,
	chatAlone: { flex: 1, minWidth: 0 } as CSSProperties,
	tabs: { display: 'flex', alignItems: 'center', gap: 4, flex: '0 1 auto', minWidth: 0, overflowX: 'auto', scrollbarWidth: 'none' } as CSSProperties,
	tab: { display: 'flex', flexShrink: 0 } as CSSProperties,
	tabLabel: { ...commonStyles.textEllipsis, maxWidth: 140 } as CSSProperties,
	frameCell: { flex: 1, display: 'flex', minWidth: 0, minHeight: 0 } as CSSProperties,
	frame: {
		flex: 1,
		display: 'flex',
		flexDirection: 'column',
		minWidth: 0,
		background: 'var(--rr-bg-card)',
		border: '1px solid var(--rr-border)',
		borderRadius: FRAME_RADIUS,
		boxShadow: 'var(--rr-shadow-idle)',
		overflow: 'hidden',
	} as CSSProperties,
	frameSlot: { flex: 1, minHeight: 0 } as CSSProperties,
	bar: { display: 'flex', alignItems: 'center', gap: 8, height: 40, flexShrink: 0, padding: '0 8px 0 14px', borderBottom: '1px solid var(--rr-border)' } as CSSProperties,
	title: { ...commonStyles.textEllipsis, flex: 1, minWidth: 0, fontSize: 13, fontWeight: 600, color: 'var(--rr-text-primary)' } as CSSProperties,
	empty: { flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center' } as CSSProperties,
};

/** Whether the document beside the conversation covers the whole stage. */
export const useStageExpanded = (): boolean => useSyncExternalStore(subscribeStageExpanded, isStageExpanded, isStageExpanded);

/** Gives the document the whole stage, or brings the conversation back. The conversation stays loaded meanwhile. */
export const ExpandButton: React.FC = () => {
	const expanded = useStageExpanded();
	const label = expanded ? 'Show the chat' : 'Expand';
	return (
		<Button variant="ghost" small ariaLabel={label} title={label} onClick={() => setStageExpanded(!expanded)}>
			{expanded ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
		</Button>
	);
};

/** What the conversation on the stage has had beside it, to go back to. */
function useStageViews(): { views: StageEditor[]; hasChat: boolean; shown?: string; labelOf(id: string): string; go(view: StageEditor): void; close(view: StageEditor): void } {
	const docs = getDocs();
	const state = useSyncExternalStore(
		(listener) => docs?.subscribe(listener) ?? (() => undefined),
		() => docs?.getState()
	); // not docs.useStore(): there may be no Documents yet
	const { chat, beside } = state ? stageOf(state, stageChat()) : ({} as StagePick);
	return {
		hasChat: !!chat,
		shown: beside?.id,
		views: state && chat ? stageViews(state, chat.id, beside?.id) : [],
		labelOf: (id) => state?.editors[id]?.label ?? '',
		go: (view) => docs?.setActiveEditor(view.groupId, view.index),
		close: (view) => docs && void closeBeside(docs, view.id),
	};
}

/** Whether a conversation is on the stage: a document opened with none has it alone. */
export const useStageHasChat = (): boolean => useStageViews().hasChat;

/** The name of the document in the frame; with more than one to go between, a tab for each. */
export const StageTabs: React.FC<{ title: string; titleStyle: CSSProperties }> = ({ title, titleStyle }) => {
	const { views, shown, labelOf, go, close } = useStageViews();
	if (views.length < 2)
		return (
			<span style={titleStyle} title={title}>
				{title}
			</span>
		);
	return (
		<div role="group" aria-label="Open in this session" style={styles.tabs}>
			{views.map((view) => {
				const on = view.id === shown;
				return (
					<span key={view.id} style={styles.tab}>
						<Button variant={on ? 'secondary' : 'ghost'} small pressed={on} title={labelOf(view.id)} onClick={() => go(view)}>
							<span style={styles.tabLabel}>{labelOf(view.id)}</span>
						</Button>
						<Button variant="ghost" small iconOnly ariaLabel={`Close ${labelOf(view.id)}`} title="Close" onClick={() => close(view)}>
							<X size={12} />
						</Button>
					</span>
				);
			})}
		</div>
	);
};

/** The bar of a document that has none of its own, or not yet: its name or tabs, Expand and Close. */
export const StageBar: React.FC = () => {
	const { hasChat, shown, labelOf } = useStageViews();
	const docs = getDocs();
	return (
		<div style={styles.bar}>
			<StageTabs title={shown ? labelOf(shown) : ''} titleStyle={styles.title} />
			<span style={{ marginLeft: 'auto' }} />
			{hasChat && <ExpandButton />}
			<Button variant="ghost" small ariaLabel="Close" title="Close" onClick={() => docs && void closeBeside(docs)}>
				<X size={14} />
			</Button>
		</div>
	);
};

/** The style of an editor placed over a slot, in place of its style in its pane. */
export function liftedStyle(rect: Rect, framed: boolean): CSSProperties {
	return {
		position: 'fixed',
		...rect,
		display: 'flex',
		flexDirection: 'column',
		visibility: 'visible',
		zIndex: 1,
		overflow: 'hidden',
		transformOrigin: '0 0',
		...(framed ? { borderRadius: FRAME_RADIUS - 1 } : {}),
	};
}

// =============================================================================
// THE STAGE
// =============================================================================

/** What {@link useBuilderStage} answers. */
interface BuilderStageState {
	pick: StagePick;
	chatSlot: React.RefObject<HTMLDivElement>;
	frameSlot: React.RefObject<HTMLDivElement>;
	/** Editor id to where it is placed: the stage's two, or the same two while they fly back to Coder. */
	lift: Lift;
}

/** Builder with no document open, on the stage and in an empty pane of the split layout. */
export const NothingOpen: React.FC<{ onNewSession: () => void }> = ({ onNewSession }) => (
	<div style={styles.empty}>
		<EmptyState title="Nothing open" description="Start a new session to build something." action={<Button onClick={onNewSession}>New session</Button>} />
	</div>
);

/** Draws the slots, the bar of a document that has none of its own, and the empty state. The editors are placed over the slots. */
export const BuilderStage: React.FC<{ stage: BuilderStageState; onNewSession: () => void }> = ({ stage: { pick, chatSlot, frameSlot }, onNewSession }) => {
	const { chat, beside } = pick;
	const expanded = useStageExpanded();
	const chatShown = !!chat && !(expanded && beside);
	if (!chat && !beside) {
		return (
			<div style={styles.stage}>
				<NothingOpen onNewSession={onNewSession} />
			</div>
		);
	}
	return (
		<div data-rr-stage="builder" style={styles.stage}>
			{chatShown && <div ref={chatSlot} style={beside ? styles.chatBeside : styles.chatAlone} />}
			{beside && (
				<div style={{ ...styles.frameCell, padding: chatShown ? '16px 16px 16px 0' : 16 }}>
					<div style={styles.frame}>
						{/* An app draws its own bar (BuilderPreviewBar): it knows the build and the publish */}
						{!isAppDocument(beside.uri) && <StageBar />}
						<div ref={frameSlot} style={styles.frameSlot} />
					</div>
				</div>
			)}
		</div>
	);
};

/**
 * Measures the slots, places the two editors over them, and flies them between their pane and their slot on a
 * mode switch (transform only: each is laid out once, at its destination). An ancestor with a transform, filter
 * or contain would place the fixed editors against itself instead of the window.
 *
 * @param docs - The app's Documents.
 * @param state - Its state.
 * @param on - Whether the stage shows.
 * @param root - The editors' container; an editor is found in it by `data-rr-editor`.
 */
export function useBuilderStage(docs: Documents, state: DocumentsState, on: boolean, root: React.RefObject<HTMLElement>): BuilderStageState {
	const lastChat = useRef<string>();
	// the editors open when the stage came on; a session started later takes no app from Coder's panes
	const fromCoder = useRef<ReadonlySet<string>>();
	if (!on) fromCoder.current = undefined;
	else fromCoder.current ??= new Set(Object.keys(state.editors));
	const pick = stageOf(state, lastChat.current, fromCoder.current);
	const chatId = pick.chat?.id;
	const besideId = pick.beside?.id;
	const besideUri = pick.beside?.uri;
	lastChat.current = chatId;

	useEffect(() => {
		setStage(on, chatId);
		return () => setStage(false, undefined);
	}, [on, chatId]);

	// step: expanded lasts while this conversation and a document beside it are on screen
	const expanded = useStageExpanded();
	const hasBeside = !!besideId;
	useEffect(() => () => setStageExpanded(false), [on, chatId, hasBeside]);

	// step: what shows beside a conversation is kept with it, so it comes back with that session
	useEffect(() => {
		if (!on || !chatId) return;
		if (besideUri) keepBeside(docs, chatId, besideUri);
		// step: a session started on the stage has nothing beside it: noted, so it takes no other session's app after a mode switch or a reload
		else if (!fromCoder.current?.has(chatId) && docs.getState().editors[chatId]?.viewState?.beside === undefined) keepBeside(docs, chatId, null);
	}, [docs, on, chatId, besideUri]);

	const chatSlot = useRef<HTMLDivElement>(null);
	const frameSlot = useRef<HTMLDivElement>(null);
	const [slots, setSlots] = useState<{ chat?: Rect; frame?: Rect }>({});
	// Coder, just after a switch: the two editors placed over their own panes while they fly back
	const [landing, setLanding] = useState<Lift | null>(null);
	const editorEl = (id: string | undefined): HTMLElement | null => (id ? (root.current?.querySelector<HTMLElement>(`[data-rr-editor="${id}"]`) ?? null) : null);

	// step: the slots, measured before paint and on every change of their box
	useLayoutEffect(() => {
		if (!on) {
			setSlots({});
			return;
		}
		const measure = (): void =>
			setSlots((prev) => {
				const chat = rectOf(chatSlot.current);
				const frame = rectOf(frameSlot.current);
				return sameRect(prev.chat, chat) && sameRect(prev.frame, frame) ? prev : { ...(chat ? { chat } : {}), ...(frame ? { frame } : {}) };
			});
		measure();
		// drawn before this paint, so an editor never trails its slot while the sidebar moves
		const observer = new ResizeObserver(() => flushSync(measure));
		for (const el of [root.current, chatSlot.current, frameSlot.current]) if (el) observer.observe(el);
		window.addEventListener('resize', measure);
		return () => {
			observer.disconnect();
			window.removeEventListener('resize', measure);
		};
	}, [on, chatId, besideUri, expanded, root]);

	// step: where the two editors are just before the switch. Read during render, while the DOM is still the
	// old mode's; a flight under way is part of it, so a second switch starts from where the first one got to
	// (also read when a document joins or leaves the stage, so the conversation glides instead of jumping)
	const place = on ? `stage ${chatId} ${hasBeside}` : 'coder';
	const was = useRef(place);
	const from = useRef<Lift | null>(null);
	const within = useRef(false);
	if (was.current !== place) {
		within.current = on && was.current.startsWith(`stage ${chatId} `);
		const switched = within.current || !on || was.current === 'coder';
		was.current = place;
		const seen: Lift = {};
		for (const id of [chatId, besideId]) {
			const rect = rectOf(editorEl(id));
			if (id && rect) seen[id] = rect;
		}
		from.current = switched ? seen : null;
	}

	useLayoutEffect(() => {
		// step: back on the stage during a flight to Coder: the slots place the editors again
		if (on && landing) setLanding(null);
		const start = from.current;
		if (!start) return;
		// step: the slots are measured in this same pass; wait for them, unless there is nothing to place
		if (on && !slots.chat && !slots.frame && (chatId || besideId)) return;
		if (!on && !landing) {
			// step: Coder: each editor its pane shows is placed over that pane for the flight
			const to: Lift = {};
			for (const id of Object.keys(start)) {
				const rect = rectOf(editorEl(id));
				if (rect && rect.width > 0 && rect.height > 0) to[id] = rect;
			}
			if (reducedMotion() || Object.keys(to).length === 0) {
				from.current = null;
				return;
			}
			setLanding(to);
			return;
		}
		from.current = null;
		const flights: Animation[] = [];
		for (const [id, a] of Object.entries(start)) {
			const el = editorEl(id);
			// an older browser without it lands at once
			if (!el?.getAnimations) continue;
			for (const running of el.getAnimations()) running.cancel();
			if (reducedMotion()) continue;
			const b = rectOf(el);
			if (!b || b.width === 0 || b.height === 0) continue;
			// within the stage a slide only: scaling the text by so much would smear it
			const slide = id === chatId ? a.left + a.width / 2 - (b.left + b.width / 2) : 24;
			const frames: Keyframe[] = within.current
				? [
						{ transform: `translateX(${slide}px)`, opacity: id === chatId ? 1 : 0 },
						{ transform: 'none', opacity: 1 },
					]
				: a.width > 0 && a.height > 0
					? [{ transform: `translate(${a.left - b.left}px, ${a.top - b.top}px) scale(${a.width / b.width}, ${a.height / b.height})` }, { transform: 'none' }]
					: [{ opacity: 0 }, { opacity: 1 }];
			flights.push(el.animate(frames, { duration: FLIGHT_MS, easing: EASE }));
		}
		if (!on) {
			const mine = landing;
			void Promise.allSettled(flights.map((flight) => flight.finished)).then(() => setLanding((current) => (current === mine ? null : current)));
		}
		// eslint-disable-next-line react-hooks/exhaustive-deps -- editorEl reads the DOM; the ids are read as of the switch
	}, [on, slots, landing]);

	const lift: Lift = on ? { ...(chatId && slots.chat ? { [chatId]: slots.chat } : {}), ...(besideId && slots.frame ? { [besideId]: slots.frame } : {}) } : (landing ?? {});
	return { pick, chatSlot, frameSlot, lift };
}
