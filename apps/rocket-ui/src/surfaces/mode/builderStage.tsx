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

import React, { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import type { CSSProperties } from 'react';
import { flushSync } from 'react-dom';
import { Maximize2, Minimize2, X } from 'lucide-react';
import type { Documents, DocumentsState } from 'shell';
import { Button, commonStyles, EASE, EmptyState, typedPrefs, usePref, useWorkspace } from 'shell';
import { reducedMotion } from 'shared/components/catalog/catalogStyles';
import { getDocs } from '../../docs';
import { appPrefsStore } from '../devtools/devToolPins';
import { fadeIn, MOVE_MS } from './stageMotion';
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
const CHAT_MIN = 340;
const CHAT_MAX = 600;
/** What a widened conversation leaves the document. */
const BESIDE_MIN = 480;
const CHAT_STEP = 16;
const STRIP_WIDTH = 12;
const FRAME_RADIUS = 12;

function rectOf(el: Element | null | undefined): Rect | undefined {
	if (!el) return undefined;
	const { left, top, width, height } = el.getBoundingClientRect();
	return { left, top, width, height };
}

const sameRect = (a?: Rect, b?: Rect): boolean => a === b || (!!a && !!b && a.left === b.left && a.top === b.top && a.width === b.width && a.height === b.height);

/** The conversation's width in the app's prefs partition, beside the mode's key. */
interface StagePrefs {
	builderChatWidth: number;
}

/** A width the conversation may have. In a narrow window it can still be the default, as it is without a drag. */
const clampChat = (width: number, stageWidth: number): number => Math.round(Math.max(CHAT_MIN, Math.min(width, CHAT_MAX, Math.max(CHAT_WIDTH, stageWidth - BESIDE_MIN))));

// =============================================================================
// STYLES
// =============================================================================

/** Hover and press for the buttons of the stage's two bars, and the line of the strip between the panes. */
const CSS = `
[data-rr-stage-bar] button { transition: box-shadow .12s, transform .12s; }
[data-rr-stage-bar] button:not(:disabled):hover { box-shadow: inset 0 0 0 999px color-mix(in srgb, currentColor 8%, transparent); }
[data-rr-stage-bar] button:not(:disabled):active { transform: scale(.97); }
[data-rr-stage-tab] button { background: none; }
[data-rr-stage-tab] { border: solid transparent; border-width: 1px 1px 0; color: var(--rr-text-secondary); }
[data-rr-stage-tab]:hover { background: var(--rr-bg-toolbar-hover); color: var(--rr-text-primary); }
[data-rr-stage-tab="on"], [data-rr-stage-tab="on"]:hover { background: var(--rr-bg-default); border-color: var(--rr-border); color: var(--rr-text-primary); }
[data-rr-stage-bar] [data-rr-stage-tab] button:not(:disabled):hover { box-shadow: none; }
[data-rr-stage-bar] [data-rr-stage-tab] button:not(:disabled):active { transform: none; }
[data-rr-stage-tab] button:focus-visible { outline: 2px solid var(--rr-border-focus); outline-offset: -2px; }
[data-rr-stage-tab] [data-rr-tab-close] { opacity: 0; }
[data-rr-stage-tab="on"] [data-rr-tab-close], [data-rr-stage-tab]:hover [data-rr-tab-close], [data-rr-tab-close]:focus-visible { opacity: 1; }
[data-rr-stage-tab] [data-rr-tab-close]:hover { background: color-mix(in srgb, currentColor 12%, transparent); }
@media (hover: none) { [data-rr-stage-tab] [data-rr-tab-close] { opacity: 1; } }
[data-rr-stage-strip]::after { content: ''; position: absolute; top: 0; bottom: 0; left: 5px; width: 2px; background: transparent; }
[data-rr-stage-strip]:hover::after, [data-rr-stage-strip]:focus-visible::after { background: var(--rr-border-hover); }
[data-rr-stage-strip]:focus { outline: none; }
/* The shell's Modal draws in place, inside its editor's layer: while one is open, its editor goes over the other one,
   (!important: its place sets z-index inline), and the stage's host (RocketApp) over the sidebar's plan card, at the layer
   of the shell's own dialogs (.rr-ovl-scrim), under popups and toasts */
[data-rr-editor]:has([role="dialog"][aria-modal="true"]) { z-index: 4 !important; }
[data-rr-stage-host]:has([data-rr-editor] [role="dialog"][aria-modal="true"]) { z-index: 200; }
@media (prefers-reduced-motion: reduce) {
	[data-rr-stage-bar] button { transition: none; }
	[data-rr-stage-bar] button:not(:disabled):active { transform: none; }
}
@media (forced-colors: active) {
	[data-rr-stage-strip]:hover::after, [data-rr-stage-strip]:focus-visible::after { background: Highlight; }
}
`;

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
	chatBeside: { flexShrink: 0 } as CSSProperties,
	// over both editors, which are placed at 1; the layer is over everything while the strip is dragged
	strip: { position: 'absolute', top: 0, bottom: 0, width: STRIP_WIDTH, zIndex: 2, cursor: 'col-resize', touchAction: 'none' } as CSSProperties,
	dragLayer: { position: 'absolute', top: 0, right: 0, bottom: 0, left: 0, zIndex: 3, cursor: 'col-resize' } as CSSProperties,
	chatAlone: { flex: 1, minWidth: 0 } as CSSProperties,
	// over the bar's bottom line, so the selected tab runs into the document below it
	tabs: { display: 'flex', alignItems: 'flex-end', alignSelf: 'stretch', gap: 2, flex: '0 1000 auto', minWidth: 110, marginBottom: -1, overflowX: 'auto', overflowY: 'hidden', scrollbarWidth: 'none' } as CSSProperties,
	tab: { display: 'flex', alignItems: 'center', flexShrink: 0, boxSizing: 'border-box', height: 33, paddingRight: 4, borderRadius: '8px 8px 0 0' } as CSSProperties,
	tabName: { ...commonStyles.textEllipsis, height: '100%', maxWidth: 164, padding: '0 4px 0 12px', border: 'none', borderRadius: '8px 0 0 0', color: 'inherit', fontFamily: 'inherit', fontSize: 12, fontWeight: 500, cursor: 'pointer' } as CSSProperties,
	// a flex item of its tab, or of the bar: it gives way and is cut, never pushed out over what is next to it
	status: { ...commonStyles.textEllipsis, flex: '0 1 auto', minWidth: 0, maxWidth: 180, marginLeft: 6, fontSize: 12, fontWeight: 400, color: 'var(--rr-text-secondary)' } as CSSProperties,
	tabClose: { display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0, width: 24, height: 24, padding: 0, border: 'none', borderRadius: 6, color: 'inherit', cursor: 'pointer' } as CSSProperties,
	frameCell: { flex: 1, display: 'flex', minWidth: 0, minHeight: 0 } as CSSProperties,
	frame: {
		flex: 1,
		display: 'flex',
		flexDirection: 'column',
		minWidth: 0,
		background: 'var(--rr-bg-card)',
		border: '1px solid var(--rr-border)',
		borderRadius: FRAME_RADIUS,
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
		<Button variant="ghost" small iconOnly ariaLabel={label} title={label} onClick={() => setStageExpanded(!expanded)}>
			{expanded ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
		</Button>
	);
};

/** What the conversation on the stage has had beside it, to go back to. */
function useStageViews(): { views: StageEditor[]; hasChat: boolean; shown?: string; labelOf(id: string): string; go(view: StageEditor): void; close(view: StageEditor): void } {
	const docs = getDocs();
	const state = useSyncExternalStore(
		(listener) => docs?.subscribe(listener) ?? (() => undefined),
		() => docs?.getState(),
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

/**
 * The name of the document in the frame; with more than one to go between, a tab for each.
 *
 * @param props.status - What the document in the frame is doing, said right after its own name: after the row of tabs
 *   it would read as the last tab's. Empty: nothing now, with its place kept for a screen reader to hear the next one.
 */
export const StageTabs: React.FC<{ title: string; titleStyle: CSSProperties; status?: string }> = ({ title, titleStyle, status }) => {
	const { views, shown, labelOf, go, close } = useStageViews();
	// in a narrow bar the tabs scroll: the selected one stays in view
	const shownTab = useRef<HTMLSpanElement>(null);
	const count = views.length;
	// braces on purpose: newer browsers return a Promise from scrollIntoView, and React would call it as the effect's cleanup
	useEffect(() => {
		shownTab.current?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
	}, [shown, count, status]);
	const said = status === undefined ? null : (
		<span role="status" title={status || undefined} style={status ? styles.status : undefined}>
			{status}
		</span>
	);
	if (views.length < 2)
		return (
			<>
				<span style={titleStyle} title={title}>
					{title}
				</span>
				{said}
			</>
		);
	return (
		<div role="group" aria-label="Open in this chat" style={styles.tabs}>
			{views.map((view) => {
				const on = view.id === shown;
				return (
					<span key={view.id} ref={on ? shownTab : undefined} data-rr-stage-tab={on ? 'on' : ''} style={styles.tab}>
						<button type="button" aria-pressed={on} title={labelOf(view.id)} style={styles.tabName} onClick={() => go(view)}>
							{labelOf(view.id)}
						</button>
						{on && said}
						<button type="button" data-rr-tab-close="" aria-label={`Close ${labelOf(view.id)}`} title={`Close ${labelOf(view.id)}`} style={styles.tabClose} onClick={() => close(view)}>
							<X size={13} />
						</button>
					</span>
				);
			})}
		</div>
	);
};

/** The bar's own Close, for a document alone in it: with tabs, each closes from its own. */
export const StageClose: React.FC<{ name: string; onClose: () => void }> = ({ name, onClose }) => {
	const { views } = useStageViews();
	if (views.length > 1) return null;
	const label = name ? `Close ${name}` : 'Close';
	return (
		<Button variant="ghost" small iconOnly ariaLabel={label} title={label} onClick={onClose}>
			<X size={14} />
		</Button>
	);
};

/** The bar of a document that has none of its own, or not yet: its name or tabs, Expand and Close. */
export const StageBar: React.FC = () => {
	const { hasChat, shown, labelOf } = useStageViews();
	const docs = getDocs();
	return (
		<div data-rr-stage-bar="" style={styles.bar}>
			<StageTabs title={shown ? labelOf(shown) : ''} titleStyle={styles.title} />
			<span style={{ marginLeft: 'auto' }} />
			{hasChat && <ExpandButton />}
			<StageClose name={shown ? labelOf(shown) : ''} onClose={() => docs && void closeBeside(docs)} />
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
		<EmptyState title="Nothing open" description="Start a new chat to build something." action={<Button onClick={onNewSession}>New chat</Button>} />
	</div>
);

/** Draws the slots, the bar of a document that has none of its own, and the empty state. The editors are placed over the slots. */
export const BuilderStage: React.FC<{ stage: BuilderStageState; onNewSession: () => void }> = ({ stage: { pick, chatSlot, frameSlot }, onNewSession }) => {
	const { chat, beside } = pick;
	const expanded = useStageExpanded();
	const chatShown = !!chat && !(expanded && beside);
	// step: the conversation's width: the one being dragged, else the saved one, else the default
	const { activeAppId } = useWorkspace();
	const prefs = useMemo(() => typedPrefs<StagePrefs>(appPrefsStore(activeAppId)), [activeAppId]);
	const saved = usePref(prefs, 'builderChatWidth');
	const [dragged, setDragged] = useState<number | null>(null);
	const grab = useRef<{ x: number; from: number; to?: number } | null>(null);
	const chatWidth = dragged ?? (typeof saved === 'number' && saved >= CHAT_MIN && saved <= CHAT_MAX ? saved : CHAT_WIDTH);
	// a width saved in a wider window still leaves the document its room in this one
	const chatCss = `min(${chatWidth}px, max(${CHAT_WIDTH}px, 100% - ${BESIDE_MIN}px))`;
	/** The conversation's width on screen, and the stage's. */
	const measured = (): [chat: number, stage: number] => [chatSlot.current?.offsetWidth ?? chatWidth, chatSlot.current?.parentElement?.offsetWidth ?? 0];
	const endDrag = (): void => {
		if (grab.current?.to !== undefined) prefs.set('builderChatWidth', grab.current.to);
		grab.current = null;
		setDragged(null);
	};
	if (!chat && !beside) {
		return (
			<div style={styles.stage}>
				<NothingOpen onNewSession={onNewSession} />
			</div>
		);
	}
	return (
		<div data-rr-stage="builder" style={styles.stage}>
			<style>{CSS}</style>
			{chatShown && <div ref={chatSlot} style={beside ? { ...styles.chatBeside, width: chatCss } : styles.chatAlone} />}
			{chatShown && beside && (
				<div
					role="separator"
					aria-orientation="vertical"
					aria-label="Resize the chat"
					aria-valuenow={chatWidth}
					aria-valuemin={CHAT_MIN}
					aria-valuemax={CHAT_MAX}
					tabIndex={0}
					data-rr-stage-strip=""
					style={{ ...styles.strip, left: `calc(${chatCss} - ${STRIP_WIDTH / 2}px)` }}
					onPointerDown={(e) => {
						if (e.button !== 0) return;
						e.preventDefault();
						e.currentTarget.setPointerCapture(e.pointerId);
						grab.current = { x: e.clientX, from: measured()[0] };
					}}
					onPointerMove={(e) => {
						const held = grab.current;
						if (!held || (held.to === undefined && e.clientX === held.x)) return;
						held.to = clampChat(held.from + e.clientX - held.x, measured()[1]);
						setDragged(held.to);
					}}
					onPointerUp={endDrag}
					onPointerCancel={endDrag}
					onDoubleClick={() => prefs.set('builderChatWidth', CHAT_WIDTH)}
					onKeyDown={(e) => {
						if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
						e.preventDefault();
						const [width, stageWidth] = measured();
						prefs.set('builderChatWidth', clampChat(width + (e.key === 'ArrowRight' ? CHAT_STEP : -CHAT_STEP), stageWidth));
					}}
				/>
			)}
			{/* keeps the pointer from the app's iframe during a drag */}
			{chatShown && beside && dragged !== null && <div style={styles.dragLayer} />}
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

	// step: a file dropped where nothing takes it would open in place of the page
	useEffect(() => {
		if (!on) return;
		const refuse = (e: DragEvent): void => {
			if (e.defaultPrevented || !e.dataTransfer?.types.includes('Files')) return;
			e.preventDefault();
			if (e.type === 'dragover') e.dataTransfer.dropEffect = 'none';
		};
		window.addEventListener('dragover', refuse);
		window.addEventListener('drop', refuse);
		return () => {
			window.removeEventListener('dragover', refuse);
			window.removeEventListener('drop', refuse);
		};
	}, [on]);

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
	// (also read when a document joins or leaves the stage or takes all of it, so the conversation glides instead of jumping)
	const place = on ? `stage ${chatId} ${hasBeside} ${expanded && hasBeside}` : 'coder';
	const was = useRef(place);
	const from = useRef<Lift | null>(null);
	const within = useRef(false);
	const wasShown = useRef({ chat: false, frame: false });
	// another conversation came on the stage, and whether another document came with it
	const swapped = useRef<{ beside: boolean } | null>(null);
	const lastBeside = useRef(besideId);
	if (was.current !== place) {
		within.current = on && was.current.startsWith(`stage ${chatId} `);
		const switched = within.current || !on || was.current === 'coder';
		was.current = place;
		wasShown.current = { chat: !!chatSlot.current, frame: !!frameSlot.current };
		const seen: Lift = {};
		for (const id of [chatId, besideId]) {
			const rect = rectOf(editorEl(id));
			if (id && rect) seen[id] = rect;
		}
		from.current = switched ? seen : null;
		swapped.current = switched ? null : { beside: lastBeside.current !== besideId };
	}
	lastBeside.current = besideId;

	// step: another conversation has no place to slide from: it fades in, and what is beside it only when that changed too
	useLayoutEffect(() => {
		const swap = swapped.current;
		swapped.current = null;
		if (!on || !swap) return;
		fadeIn(editorEl(chatId));
		if (!swap.beside) return;
		fadeIn(editorEl(besideId));
		if (!wasShown.current.frame) fadeIn(frameSlot.current?.parentElement);
		// eslint-disable-next-line react-hooks/exhaustive-deps -- once a switch; the ids are read as of it
	}, [place]);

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
		// step: the frame drawn for a document that joins the conversation fades in with it
		if (on && within.current && !wasShown.current.frame) fadeIn(frameSlot.current?.parentElement);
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
			// (the conversation back from behind an expanded document has no place to slide from: it fades in)
			const glides = id === chatId && wasShown.current.chat;
			const slide = glides ? a.left + a.width / 2 - (b.left + b.width / 2) : id === chatId ? -24 : 24;
			const seen = glides || (id === besideId && wasShown.current.frame);
			const frames: Keyframe[] = within.current
				? [
						{ transform: `translateX(${slide}px)`, opacity: seen ? 1 : 0 },
						{ transform: 'none', opacity: 1 },
					]
				: a.width > 0 && a.height > 0
					? [{ transform: `translate(${a.left - b.left}px, ${a.top - b.top}px) scale(${a.width / b.width}, ${a.height / b.height})` }, { transform: 'none' }]
					: [{ opacity: 0 }, { opacity: 1 }];
			flights.push(el.animate(frames, { duration: MOVE_MS, easing: EASE }));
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
