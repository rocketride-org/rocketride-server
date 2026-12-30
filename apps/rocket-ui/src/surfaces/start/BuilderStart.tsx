// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Builder mode's start screen: the empty view of an Agent conversation tab (AgentHost.startScreen). The box
 * sends the conversation's first message in place; under it a shelf (StartShelf) holds the workspace's apps and
 * ideas, which stay put while the person types: an idea shows its prompt in the empty box and a click keeps it (text of
 * the person's own that it replaced is one press away), an app opens like a browser's new tab page
 * (openFromStart). One chip in the box's model slot opens a tray in the box drawing the shared model
 * panel (ConnectModelCard). Until the model the first turn will ask can answer, the chip says the step left and
 * Start opens the tray, the text staying in the box and going out by itself once a model is connected there; once
 * it can, the chip names the model, plain, and opens a short model menu (StartModelMenu) whose last row opens the
 * tray to change the model or set the media models. A model the provider's connection does not allow is left out
 * of both, and the conversation moves to one it allows. Readiness
 * is read again when the person's connections change (the shell's connections store, which also reloads
 * when the window gets the focus), and when the window, the page or this screen gets the focus back. Coder
 * mode keeps the stock welcome.
 */

import React, { useCallback, useEffect, useId, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { ArrowUp, Plus } from 'lucide-react';
import { Button, commonStyles, getClient, useConnections } from 'shell';
import type { Documents } from 'shell';
import { AgentSession } from 'shared/modules/agent/agent';
import { findAgentHost, type AgentStartScreen, type AgentStartViewProps } from 'shared/modules/agent/host';
import { useAgentSessionState, type AgentMascotState } from 'shared/modules/agent/agentStatus';
import { readModelSetup, type ModelSetup } from 'shared/modules/agent/modelEngine';
import { fillPromptBox } from 'shared/tools/agent/AgentConversation';
import { getDocs } from '../../docs';
import { builderUri, findEditor } from '../../agent/userView';
import { openings } from './chatAbout';
import { appPrefsStore } from '../devtools/devToolPins';
import { ROCKET_MODE_KEY, rocketModeOf } from '../mode/rocketMode';
import { scanApps, type StoredApp } from '../preview/session/appStore';
import { setStartState } from '../tour/tourStops';
import { isStageOn, showsTarget } from '../mode/stagePlace';
import { STAGE_IN } from '../mode/stageMotion';
import { reducedMotion } from 'shared/components/catalog/catalogStyles';
import type { MediaKind } from 'shared/modules/agent/model';
import { focusFirstIn, mayMoveFocus, type ModelKind } from 'shared/tools/agent/ModelPanel';
import { useMediaSettings } from 'shared/tools/agent/PickerParts';
import { ConnectChip, ConnectTray, chipText } from './ConnectModelCard';
import { dropAndDock } from './dropAndDock';
import { KindMascot } from './KindMascot';
import { StartModelMenu } from './StartModelMenu';
import { AppPicture } from './AppCover';
import { IDEAS, SHELF, SHELF_CSS, SHELF_ITEM, SHELF_MIN_WIDTH, SHELF_PLACES, ShelfCard, ideaIn, isIdea, missingMedia, needsText } from './StartShelf';
import { FOLD_MS, Fold, START_CSS } from './startMotion';
import { allowedSetup, askedReady, modelAllowedBy, readinessOf, type SetupRead, type TurnModel } from './readiness';

/** How many apps the shelf shows; ideas take the places left. */
const MAX_APPS = 3;

/** The prompt box grows with its text up to this share of the window's height, then scrolls. */
const MAX_BOX_SHARE = 0.4;
/** It stops sooner where it would push the shelf out of view, but always grows by this much: two lines. */
const MIN_BOX_GROWTH = 45;

// =============================================================================
// STYLES
// =============================================================================

/** The row gaps of the column and of the prompt box, and of what folds open in them. */
const COLUMN_GAP = 28;
const BOX_GAP = 8;
/** The prompt box's padding, which the tray reaches across to its sides. */
const BOX_PAD = 14;
/** The text column's width, and the wider shelf's under it. */
const TEXT_WIDTH = 680;
const SHELF_WIDTH = 960;
/** Under this width an idea's prompt takes up to five lines: the empty box keeps room for them, so a preview moves nothing. */
const ROOMY_BOX_WIDTH = 600;
/** How long a preview outlasts the pointer, so moving along the shelf does not flash the resting line between two prompts. */
const PREVIEW_LINGER_MS = 90;
/** Under this width the tray's kinds lie in a row above its list. */
const PANES_MIN_WIDTH = 520;

/** How far the column rides up while the model tray is open: about half the tray's height. */
const TRAY_LIFT = 200;
/** The ride, a little slower than the fold so the two read as one move; nothing for reduced motion. */
const COLUMN_LIFT = reducedMotion() ? 'none' : 'margin-top 280ms cubic-bezier(.2,.8,.2,1)';

// Spacing is grid gaps or margins, never flex gap (Chrome 84 / Safari 14.1).
const styles: Record<string, CSSProperties> = {
	// Fills the empty thread and scrolls on its own when the pane is short.
	root: {
		alignSelf: 'stretch',
		width: '100%',
		overflowY: 'auto',
		display: 'flex',
		justifyContent: 'center',
		// room for a scroll bar at both sides, so one that comes with the tray moves nothing sideways
		scrollbarGutter: 'stable both-edges',
	},
	// Placed from the top, never centred: what opens, wraps or arrives below moves only what is under it. The offset
	// puts it about where centring did (half its height with the apps listed is 256px), and is nothing in a short window
	column: {
		width: '100%',
		maxWidth: SHELF_WIDTH,
		alignSelf: 'flex-start',
		marginTop: 'max(0px, calc(50vh - 256px))',
		transition: COLUMN_LIFT,
		padding: '32px 4px',
		display: 'grid',
		gridTemplateColumns: 'minmax(0, 1fr)',
		rowGap: COLUMN_GAP,
	},
	// with the model tray open the column rides up by half the tray, so the long list is on view without a scroll
	columnLifted: {
		width: '100%',
		maxWidth: SHELF_WIDTH,
		alignSelf: 'flex-start',
		marginTop: `max(0px, calc(50vh - 256px - ${TRAY_LIFT}px))`,
		transition: COLUMN_LIFT,
		padding: '32px 4px',
		display: 'grid',
		gridTemplateColumns: 'minmax(0, 1fr)',
		rowGap: COLUMN_GAP,
	},
	// the hero and the box: one of the column's items, as wide as its text and spaced as the column spaces its own
	ask: { width: '100%', maxWidth: TEXT_WIDTH, justifySelf: 'center', boxSizing: 'border-box', display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', rowGap: COLUMN_GAP },
	// an item and what folds open under it, whose space above folds with it
	folds: { display: 'grid' },
	text: { width: '100%', maxWidth: TEXT_WIDTH, justifySelf: 'center', boxSizing: 'border-box' },
	hero: {
		position: 'relative',
		display: 'grid',
		justifyItems: 'center',
		textAlign: 'center',
		rowGap: 10,
		color: 'var(--rr-text-primary)',
	},
	title: {
		margin: 0,
		fontSize: 24,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
	},
	textarea: {
		boxSizing: 'border-box',
		minHeight: 72,
		overflowY: 'auto',
		resize: 'none',
		border: 'none',
		outline: 'none',
		background: 'transparent',
		color: 'var(--rr-text-primary)',
		fontFamily: 'inherit',
		fontSize: 15,
		lineHeight: 1.5,
	},
	// wraps in a narrow pane: the hint above, the picker and the button below; row space is the items' top margin
	boxRow: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		justifyContent: 'space-between',
		marginTop: -6,
	},
	boxEnd: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		justifyContent: 'flex-end',
		marginLeft: 'auto',
		marginTop: 6,
		minWidth: 0,
		maxWidth: '100%',
	},
	startButton: { marginLeft: 8 },
	hint: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		marginRight: 4,
		marginTop: 6,
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
	},
	hintPart: { marginRight: 8 },
	notice: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		margin: 0,
		fontSize: 12,
		color: 'var(--rr-text-primary)',
	},
	noticeText: { marginRight: 8 },
	// nearer to the shelf than the column's gap
	blank: { display: 'flex', justifyContent: 'center', marginTop: -10 },
	blankIcon: { display: 'inline-flex', marginRight: 6, color: 'var(--rr-text-secondary)' },
};

/** Blank app's look, a small ghost button, its border following the hover. */
const blankStyle = (hovered: boolean): CSSProperties => ({
	margin: 0,
	borderWidth: 1,
	borderStyle: 'solid',
	borderColor: hovered ? 'var(--rr-border-hover)' : 'var(--rr-border)',
	font: 'inherit',
	cursor: 'pointer',
	display: 'inline-flex',
	alignItems: 'center',
	height: 26,
	padding: '0 11px',
	borderRadius: 6,
	background: 'transparent',
	color: 'var(--rr-text-primary)',
	fontSize: 11,
	fontWeight: 400,
	whiteSpace: 'nowrap',
});

/**
 * The prompt box: focus shows on the frame around the textarea and its row, as a darker border. The
 * transparent outline is there only while focused: forced colors (High Contrast) draw it as a change on focus.
 */
const boxStyle = (focused: boolean): CSSProperties => ({
	display: 'grid',
	rowGap: BOX_GAP,
	padding: BOX_PAD,
	borderRadius: 14,
	background: 'var(--rr-bg-card)',
	border: `1px solid ${focused ? 'var(--rr-text-primary)' : 'var(--rr-border-input)'}`,
	outline: focused ? '2px solid transparent' : 'none',
	outlineOffset: -1,
});

// =============================================================================
// NAVIGATION (the start tab is a browser's new tab page)
// =============================================================================

/** The New App wizard's document. */
const WIZARD_URI = 'tool:apps/newapp';

/** Focuses the editor `editorId` wherever it now sits (a no-op when it is gone). */
function focusEditor(docs: Pick<Documents, 'getState' | 'setActiveEditor'>, editorId: string): void {
	const at = findEditor(docs.getState(), (_uri, id) => id === editorId);
	if (at) docs.setActiveEditor(at.groupId, at.index);
}

/**
 * Opens `uri` from the start tab of conversation `sessionId`. In place: focus the document's tab when it is
 * open, else open it in the start tab's group; then close the start tab and focus the document again (closing
 * can move the active index). `newTab`: an open document changes nothing; otherwise it opens behind and the
 * start tab keeps the focus. `keepStart`: Builder's stage shows the document beside this conversation, so the
 * start tab stays.
 */
export function openFromStart(docs: Pick<Documents, 'getState' | 'openStaticDocument' | 'closeEditor' | 'setActiveEditor'>, sessionId: string, uri: string, label: string, newTab: boolean, keepStart = false): void {
	const state = docs.getState();
	const start = findEditor(state, (u) => u === `tool:agent/${sessionId}`);
	const open = findEditor(state, (u) => showsTarget(uri, u));
	if (open) {
		// a background open of a document that is already open changes nothing
		if (newTab && start) return;
		docs.setActiveEditor(open.groupId, open.index);
	} else {
		docs.openStaticDocument(uri, label, undefined, start?.groupId);
	}
	if (!start || keepStart) return;
	if (newTab) {
		// behind: the start tab keeps the focus
		focusEditor(docs, start.editorId);
		return;
	}
	const target = open?.editorId ?? findEditor(docs.getState(), (u) => u === uri)?.editorId;
	docs.closeEditor(start.editorId);
	if (target) focusEditor(docs, target);
}

/** Does a card click open behind and keep the start tab? On request (Cmd/Ctrl/middle), or once the session has a draft or a sent message. */
export const opensBehind = (e: React.MouseEvent, sent: boolean, draft: string): boolean => e.metaKey || e.ctrlKey || e.button === 1 || sent || draft.trim().length > 0;

/** Does this keydown send? Enter without Shift, and not an IME commit: Safari reports that with `isComposing` false, so keyCode 229 too. */
export const sendsOnEnter = (e: Pick<React.KeyboardEvent, 'key' | 'shiftKey' | 'keyCode'> & { nativeEvent: { isComposing?: boolean } }): boolean => e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229;

/**
 * A clickable card as a real button: a plain or Cmd/Ctrl click, and a middle-click, all reach `onPress`.
 * `shelf`: drawn by the shelf's stylesheet, else as Blank app.
 * The middle button is read from mouseup, since Safari 13 has no auxclick (and no click for it either).
 */
const CardButton: React.FC<{ label?: string; onPress: (e: React.MouseEvent) => void; disabled?: boolean; shelf?: boolean; children: React.ReactNode }> = ({ label, onPress, disabled, shelf, children }) => {
	const [hovered, setHovered] = useState(false);
	const middleDown = useRef(false);
	return (
		// raw <button>: the shell Button (and Card) hands onClick no MouseEvent and passes no onMouseDown or onMouseUp, so Cmd/Ctrl and the middle button cannot be read
		<button
			type="button"
			aria-label={label}
			disabled={disabled}
			className={shelf ? SHELF_ITEM : undefined}
			style={shelf ? undefined : { ...blankStyle(hovered && !disabled), ...(disabled ? { cursor: 'default', opacity: 0.6 } : undefined) }}
			onMouseEnter={() => setHovered(true)}
			onMouseLeave={() => {
				setHovered(false);
				middleDown.current = false;
			}}
			// after the click: the pane it reaches first becomes active, and a pane the press closes is gone only after its handler ran
			onClick={(e) => void Promise.resolve().then(() => onPress(e))}
			// middle button: no autoscroll on press, and its release on the card opens a new tab
			onMouseDown={(e) => {
				middleDown.current = e.button === 1;
				if (e.button === 1) e.preventDefault();
			}}
			onMouseUp={(e) => {
				if (e.button !== 1 || !middleDown.current) return;
				e.stopPropagation();
				middleDown.current = false;
				if (!disabled) onPress(e);
			}}
		>
			{children}
		</button>
	);
};

// =============================================================================
// MODEL READINESS
// =============================================================================

/** How long a read of the models may take before it counts as failed (and Retry shows). */
const READ_CAP_MS = 15000;

/** One read of the models; 'failed' when it could not be read. */
async function readSetup(): Promise<'failed' | ModelSetup> {
	return (await readModelSetup(getClient)) ?? 'failed';
}

/**
 * Whether the model the first turn will ask can answer, read on mount, on reconnect, after a connect, on Retry,
 * and when the window, the page or this screen gets the focus back. An event's read that comes while one runs
 * waits for it and then reads once more, unless a tray connect runs (`connecting`), whose own read comes at its
 * end. Focus events are skipped while a tray connect runs and once ready (`stopRereads`). Only the newest read's
 * answer lands. `settle` reads after a connect, and `settling` is true until that read, or a newer one, has ended.
 */
function useModelRead(disabled: boolean, stopRereads: React.MutableRefObject<boolean>, connecting: React.MutableRefObject<boolean>): { read: 'reading' | 'failed' | ModelSetup; reread: (force: boolean) => void; settle: () => void; settling: boolean } {
	const [read, setRead] = useState<'reading' | 'failed' | ModelSetup>('reading');
	const [settling, setSettling] = useState(false);
	const latest = useRef(0);
	const running = useRef(false);
	// an event's read asked for while one ran: that read began before the change, so another follows it
	const queued = useRef(false);
	const reread = useCallback(
		(force: boolean) => {
			if (disabled) return;
			if (!force && running.current) {
				queued.current = true;
				return;
			}
			queued.current = false;
			const id = ++latest.current;
			running.current = true;
			void (async () => {
				let timer: ReturnType<typeof setTimeout> | undefined;
				const capped = new Promise<'failed'>((resolve) => (timer = setTimeout(() => resolve('failed'), READ_CAP_MS)));
				const next = await Promise.race([readSetup(), capped]).finally(() => clearTimeout(timer));
				if (id !== latest.current) return;
				running.current = false;
				setSettling(false);
				// step: an event's read that failed keeps what the last good one showed (a wake from sleep with
				// the socket not yet back); an asked-for one says it failed
				setRead((prev) => (next === 'failed' && !force && typeof prev === 'object' ? prev : next));
				if (queued.current && !connecting.current) reread(false);
			})();
		},
		[disabled, connecting]
	);

	// step: on mount and on reconnect; a lost connection drops every read in flight and starts over
	useEffect(() => {
		if (disabled) {
			latest.current += 1;
			running.current = false;
			queued.current = false;
			setRead('reading');
			setSettling(false);
			return;
		}
		reread(true);
	}, [disabled, reread]);
	useEffect(() => {
		const onEvent = (): void => {
			if (!stopRereads.current && !connecting.current) reread(false);
		};
		const onVisible = (): void => {
			if (document.visibilityState === 'visible') onEvent();
		};
		window.addEventListener('focus', onEvent);
		document.addEventListener('visibilitychange', onVisible);
		return () => {
			window.removeEventListener('focus', onEvent);
			document.removeEventListener('visibilitychange', onVisible);
		};
	}, [reread, stopRereads, connecting]);

	const settle = useCallback(() => {
		// no read starts without a connection, so none would end it
		if (disabled) return;
		setSettling(true);
		reread(true);
	}, [disabled, reread]);

	return { read, reread, settle, settling };
}

const CHECK_FAILED = 'Could not check your models.';
const connected = (provider: string): string => `Connected to ${provider}.`;
const NEEDS_MODEL = 'Connect a model to start.';
const noModels = (provider: string): string => `Your ${provider} connection has no models turned on.`;

/** The width of an element, followed as it changes: ResizeObserver where there is one (not Safari 13.0), else the window's resizes. */
function useWidth(ref: React.RefObject<HTMLElement>): number {
	const [width, setWidth] = useState(0);
	useEffect(() => {
		const el = ref.current;
		if (!el) return;
		const measure = (): void => setWidth(el.clientWidth);
		measure();
		if (typeof ResizeObserver === 'function') {
			const observer = new ResizeObserver(measure);
			observer.observe(el);
			return () => observer.disconnect();
		}
		window.addEventListener('resize', measure);
		return () => window.removeEventListener('resize', measure);
	}, [ref]);
	return width;
}

// =============================================================================
// THE MASCOT
// =============================================================================

/**
 * The mascot over the title, dressed for the kind of model the tray shows. Its slot keeps one height, so the screen
 * does not move: a costume stands below the planet, so the planet rises into the column's top padding to make room,
 * drawn a little smaller so that it all fits there when the pane is short.
 */
const StartMascot: React.FC<{ kind: ModelKind; state: AgentMascotState; height: number }> = ({ kind, state, height }) => {
	const size = height * 1.25;
	// plain: the planet in the middle of the slot; dressed: the foot of the costume on the slot's lower edge
	const scale = kind === 'coding' ? 1 : 0.88;
	const lift = kind === 'coding' ? height / 2 - size / 2 : height - (size * scale * 29.4) / 24;
	return (
		<div style={{ height, width: size, pointerEvents: 'none' }}>
			<style>{MASCOT_LIFT_CSS}</style>
			<div className="rr-start-mascot" style={{ transform: `translateY(${lift}px) scale(${scale})` }}>
				<KindMascot kind={kind} size={size} state={state} />
			</div>
		</div>
	);
};
/** The rise takes as long as the change of costume (KindMascot). */
const MASCOT_LIFT_CSS = '.rr-start-mascot{transform-origin:50% 0;transition:transform 460ms cubic-bezier(.25,.6,.25,1)}@media (prefers-reduced-motion:reduce){.rr-start-mascot{transition:none}}';

// =============================================================================
// COMPONENT
// =============================================================================

/** The start screen of one empty conversation. */
export const BuilderStart: React.FC<AgentStartViewProps> = ({ sessionId, disabled, draft, onSend, model }) => {
	// step: the box holds the conversation's draft, so a mode switch or a layout change keeps the text
	const [value, setValue] = useState(() => draft?.get() || openings.get(sessionId) || '');
	const [focused, setFocused] = useState(false);
	// The Ringlet shows this conversation's own state: 'listening' while the box holds text, and so on
	const mascotState = useAgentSessionState(sessionId);
	const hintId = useId();
	const [apps, setApps] = useState<StoredApp[] | null>(null);
	const boxRef = useRef<HTMLTextAreaElement>(null);
	useEffect(() => {
		draft?.set(value);
		openings.delete(sessionId);
	}, [draft, value, sessionId]);
	// step: a new session is ready to type in, unless the person is typing somewhere else or answering a dialog
	useEffect(() => {
		const at = document.activeElement;
		if (document.hasFocus() && !at?.matches('input, textarea, select, iframe, [contenteditable]') && !at?.closest('[aria-modal="true"]')) boxRef.current?.focus({ preventScroll: true });
	}, [sessionId]);

	// the first message was handed over (its send is deferred: the screen stays up until it lands)
	const sent = useRef(false);

	// step: the workspace's apps, read once connected and again on each reconnect (the same scan the Apps list runs)
	useEffect(() => {
		if (disabled) return;
		let current = true;
		scanApps()
			.then((list) => {
				if (current) setApps(list.slice(0, MAX_APPS));
			})
			.catch(() => {
				if (current) setApps([]);
			});
		return () => {
			current = false;
		};
	}, [disabled]);

	// through a ref, so the ready effect asks the picker as it is now
	const turnModel = useRef<TurnModel>(() => undefined);
	turnModel.current = (setup) => model.pick(setup.providers, setup.ready, setup.unread);
	// once ready, focus and window events read no more; a change to the person's connections always does
	const stopRereads = useRef(false);
	// a tray connect saves the key and sets the model in steps: only its own reread, at the end, counts
	const connecting = useRef(false);
	const [connectBusy, setConnectBusy] = useState(false);
	const onBusy = useCallback((busy: boolean) => {
		connecting.current = busy;
		setConnectBusy(busy);
	}, []);
	const { read, reread, settle, settling } = useModelRead(disabled, stopRereads, connecting);
	// step: the person's connections and the connection types, from the shell's one store: a change (a key
	// added, a connection fixed, disabled or deleted elsewhere, the store's reload on focus) reads the models
	// again, after ready too, so a connection that stops serving brings the chip back
	const { connections, types, status: connectionsStatus, refresh: refreshConnections } = useConnections();
	useEffect(() => {
		if (!connecting.current) reread(false);
	}, [connections, reread]);
	// step: the tray's panel tells from the connection types which providers a key alone connects; until they are read nothing is checked
	const setupRead: 'reading' | 'failed' | SetupRead = typeof read !== 'object' ? read : connectionsStatus === 'loading' ? 'reading' : { setup: read, typesRead: connectionsStatus === 'ready' };
	const modelAllowed = useMemo(() => modelAllowedBy(connections, types), [connections, types]);
	const readiness = readinessOf(setupRead, turnModel.current, modelAllowed);
	const blocked = readiness.kind === 'connect' && readiness.reason === 'no-models' ? readiness.setup.providers.find((provider) => provider.id === readiness.provider) : undefined;
	const ready = readiness.kind === 'ready';
	const trayRef = useRef<HTMLElement>(null);
	const chipRef = useRef<HTMLButtonElement>(null);
	const trayId = useId();
	const focusTray = useRef(false);
	const [trayOpen, setTrayOpen] = useState(false);
	// counts the openings: each draws a new panel, on its first pill, though the last one may still be folding away
	const [trayOpens, setTrayOpens] = useState(0);
	// the pill shown in the tray: the mascot dresses for it while the tray is open
	const [trayKind, setTrayKind] = useState<ModelKind>('coding');
	useEffect(() => {
		if (!trayOpen) setTrayKind('coding');
	}, [trayOpen]);
	// Start opened the tray: the prompt goes out once a model is ready, unless the tray is closed or the text changes
	const [startAsked, setStartAsked] = useState(false);
	stopRereads.current = ready;
	const [announce, setAnnounce] = useState('');

	// the conversation's model changed (a pick, a typed name): draw again; readiness follows from the last read
	const [, redraw] = useReducer((n: number) => n + 1, 0);
	useEffect(() => AgentSession.loaded(sessionId)?.subscribe(redraw), [sessionId]);

	// the media kind the tray opens on, for an idea that needs it; undefined: on Coding
	const [trayAsk, setTrayAsk] = useState<{ kind: MediaKind; question: string }>();
	/** Opens the tray, on a media kind when one is named; its first control takes the focus once it is drawn. */
	const openTray = (kind?: MediaKind): void => {
		focusTray.current = true;
		setTrayAsk(kind && { kind, question: needsText(kind) });
		setTrayOpens((n) => n + 1);
		setTrayOpen(true);
	};
	/** Closes the tray (never while a connect runs); the focus goes back to the chip, not to the page. */
	const closeTray = (): void => {
		if (connecting.current) return;
		if (mayMoveFocus(trayRef.current)) chipRef.current?.focus();
		focusTray.current = false;
		setStartAsked(false);
		setTrayOpen(false);
	};
	const toggleTray = (): void => {
		if (trayOpen) closeTray();
		else {
			setStartAsked(false);
			openTray();
		}
	};

	const used = ideaIn(value);
	// the ideas stay while the person writes, a little dimmed beside text of their own; one that replaces that text keeps it here
	const dimmed = value.trim() !== '' && !used;
	const [putAside, setPutAside] = useState('');
	// an idea that needs a media model says so while none is on
	const { settings: mediaSettings } = useMediaSettings(findAgentHost()?.media);
	const media = typeof read === 'object' ? read.media : undefined;
	const missing = missingMedia(used, media, mediaSettings);
	const canSend = !disabled && value.trim().length > 0;
	// with no model, Start opens the tray and the text stays in the box until one is ready; the thread asks for one when the models could not be read
	const submit = () => {
		if (!canSend) return;
		if (readiness.kind === 'connect') {
			setAnnounce(NEEDS_MODEL);
			setStartAsked(true);
			// an open tray keeps its panel, with the key typed in it or the save under way; on a media kind it opens anew, on Coding
			if (!trayOpen || (trayKind !== 'coding' && !connecting.current)) openTray();
			return;
		}
		setStartAsked(false);
		onSend(value.trim());
		sent.current = true;
		setValue('');
		setPutAside('');
		draft?.set('');
	};

	useEffect(() => {
		if (!focusTray.current || !trayOpen || !trayRef.current) return;
		focusTray.current = false;
		// step: a focus scrolls to what takes it, and the tray is still folded: every scroll it moved is put back
		const scrolled: [Element, number][] = [];
		for (let at = trayRef.current.parentElement; at; at = at.parentElement) scrolled.push([at, at.scrollTop]);
		focusFirstIn(trayRef.current);
		for (const [at, top] of scrolled) if (at.scrollTop !== top) at.scrollTop = top;
		// step: once open, a short pane scrolls as far as the tray needs (nothing when it is all on view)
		setTimeout(() => {
			trayRef.current?.scrollIntoView({ block: 'nearest', behavior: reducedMotion() ? 'auto' : 'smooth' });
		}, FOLD_MS);
	});

	// the tray closes as the model becomes able to answer, and opens again from the chip while it can; it stays
	// through a failed check, so a Retry finds it as it was
	useEffect(() => {
		if (ready) setTrayOpen(false);
	}, [ready]);
	// the setup the chip and the tray are drawn over: the card's while a model is to connect, the last read once one can
	// answer; either way without the models a connection does not allow (allowedSetup)
	const readAllowed = useMemo(() => (typeof read === 'object' ? allowedSetup(read, modelAllowed) : null), [read, modelAllowed]);
	const slotSetup = readiness.kind === 'connect' ? readiness.setup : ready ? readAllowed : null;

	// step: the connection does not allow the model the turn would ask: the conversation moves to one it does.
	// Before the ready effect below, which may send at once
	const use = readiness.kind === 'ready' ? readiness.use : undefined;
	useEffect(() => {
		if (use) model.set(use);
	}, [use?.provider, use?.model]);

	const focusBox = useRef(false);
	// the chip showed since the model was last ready: a read of its own that makes it ready is announced too
	const chipShown = useRef(false);
	if (readiness.kind === 'connect') chipShown.current = true;
	const lastRead = useRef(setupRead);
	lastRead.current = setupRead;
	const onConnected = (provider: string): void => {
		setAnnounce(connected(provider));
		settle();
		// step: a pick in a tray opened while the model could already answer (to change it): the tray closes and the box
		// takes the focus at once, as the chat's model popup does; before that, the ready effect below does both once the
		// read says the model can answer
		if (ready) {
			if (!sent.current && mayMoveFocus(trayRef.current)) boxRef.current?.focus();
			setTrayOpen(false);
			return;
		}
		focusBox.current = true;
	};
	// the chip shows again: the status line empties, so the next connect is read even if it says the same
	useEffect(() => {
		if (readiness.kind === 'connect') setAnnounce('');
	}, [readiness.kind]);
	// once ready, the box takes the focus the chip and tray had, unless the prompt went out or the person went
	// elsewhere. A connect from the tray announced itself; a read of its own announces here, and moves the
	// focus only while the box is on view
	useEffect(() => {
		if (!ready) return;
		const viaTray = focusBox.current;
		const wasShown = chipShown.current;
		focusBox.current = false;
		chipShown.current = false;
		// step: Start was pressed before there was a model: send now what it was pressed for
		if (startAsked) submit();
		if (!viaTray) {
			if (!wasShown) return;
			const provider = typeof lastRead.current === 'object' ? askedReady(lastRead.current.setup, turnModel.current) : undefined;
			setAnnounce(provider ? connected(provider.title) : 'A model is connected.');
			if (!boxRef.current || boxRef.current.getClientRects().length === 0) return;
		}
		if (!sent.current && boxRef.current && mayMoveFocus(trayRef.current)) boxRef.current.focus();
	}, [ready]);

	// the chip says Connecting until the read after a connect has ended, not what the last read said meanwhile
	const chipBusy = connectBusy || (settling && !ready);
	const boxNotice = blocked ? noModels(blocked.title) : readiness.kind === 'connect' && trayOpen && startAsked ? NEEDS_MODEL : '';

	const rootRef = useRef<HTMLDivElement>(null);
	const width = useWidth(rootRef);
	const narrow = width > 0 && width < 420;

	const shelfRef = useRef<HTMLDivElement>(null);
	// step: the box is as tall as its text, up to its share of the window and, while the tray is closed, to what leaves the
	// shelf in view; measured from 'auto' so it shrinks too, and the screen's own scroll is put back, since the short box can move it
	useLayoutEffect(() => {
		const box = boxRef.current;
		if (!box) return;
		const scrolled = rootRef.current?.scrollTop ?? 0;
		box.style.height = 'auto';
		let most = window.innerHeight * MAX_BOX_SHARE;
		if (!trayOpen && rootRef.current && shelfRef.current) {
			const room = rootRef.current.getBoundingClientRect().bottom - shelfRef.current.getBoundingClientRect().bottom - rootRef.current.scrollTop;
			most = Math.min(most, box.offsetHeight + Math.max(MIN_BOX_GROWTH, room));
		}
		box.style.height = `${Math.min(box.scrollHeight, most)}px`;
		if (rootRef.current) rootRef.current.scrollTop = scrolled;
	}, [value, width]);

	// step: the first Builder tour waits until this screen is on view (a tab kept behind another has no width)
	// and has settled: connected, its models read (or failed) and its apps read
	const tourState = width <= 0 ? null : !disabled && readiness.kind !== 'reading' && apps !== null ? 'settled' : 'loading';
	const [token] = useState(() => ({}));
	useEffect(() => {
		setStartState(token, tourState);
		return () => setStartState(token, null);
	}, [token, tourState]);

	/** An idea's prompt goes into the box, the cursor at its end; the person changes what they like and sends it. */
	const fill = (prompt: string) => {
		if (value.trim() && !isIdea(value)) setPutAside(value);
		// at once: a frame later the key pressed next would still press the button
		if (boxRef.current) fillPromptBox(boxRef.current, prompt);
	};
	// the prompt of the idea pointed at or focused shows as the empty box's placeholder: seen in place, never in the draft
	const [preview, setPreview] = useState<string | null>(null);
	const lingering = useRef<ReturnType<typeof setTimeout>>();
	const look = (prompt: string): void => {
		clearTimeout(lingering.current);
		setPreview(prompt);
	};
	const lookAway = (): void => {
		clearTimeout(lingering.current);
		lingering.current = setTimeout(() => setPreview(null), PREVIEW_LINGER_MS);
	};
	useEffect(() => () => clearTimeout(lingering.current), []);
	// the apps come first; the ideas keep the last places, so a workspace with apps still shows at least one
	const ideas = IDEAS.slice(IDEAS.length - (SHELF_PLACES - (apps?.length ?? 0)));
	const row = width > 0 && width < SHELF_MIN_WIDTH;
	const placesOf = (count: number): CSSProperties | undefined => (row ? undefined : { gridColumn: `span ${count}`, gridTemplateColumns: `repeat(${count}, minmax(0, 1fr))` });

	/** Opens a document from here: in place while the session is empty, else (or on request) in a new tab. */
	const go = (e: React.MouseEvent, uri: string, label: string) => {
		const docs = getDocs();
		const onStage = isStageOn();
		if (docs) openFromStart(docs, sessionId, uri, label, !onStage && opensBehind(e, sent.current, value), onStage);
	};
	const openWizard = (e: React.MouseEvent) => go(e, WIZARD_URI, 'Untitled');
	const openApp = (e: React.MouseEvent, app: StoredApp) => go(e, builderUri(app.id), app.name);

	// back from Settings the focus comes into this screen from outside it: read again
	const onFocusIn = (e: React.FocusEvent<HTMLDivElement>) => {
		if (!e.currentTarget.contains(e.relatedTarget as Node | null) && !stopRereads.current && !connecting.current) reread(false);
	};

	return (
		<div ref={rootRef} style={styles.root} onFocus={onFocusIn}>
			<style>{START_CSS + SHELF_CSS}</style>
			<div style={slotSetup && trayOpen ? styles.columnLifted : styles.column}>
				{/* the question and the box that answers it, as one thing for the tour to point at; laid out as the column lays them out */}
				<div data-rr-tour="builder-ask" style={styles.ask}>
				<div style={{ ...styles.folds, ...styles.text }}>
					<div data-rr-tour="builder-hero" style={styles.hero}>
						<p role="status" style={commonStyles.srOnly}>
							{readiness.kind === 'failed' ? CHECK_FAILED : announce}
						</p>
						<StartMascot state={mascotState} kind={slotSetup && trayOpen ? trayKind : 'coding'} height={narrow ? 60 : 80} />
						<h1 style={styles.title}>What do you want to build?</h1>
					</div>

					<Fold open={readiness.kind === 'failed' && !disabled} gap={COLUMN_GAP}>
						<div style={styles.notice}>
							<span style={styles.noticeText}>{CHECK_FAILED}</span>
							<Button
								variant="ghost"
								small
								onClick={() => {
									reread(true);
									void refreshConnections();
								}}
							>
								Retry
							</Button>
						</div>
					</Fold>
				</div>
				<div className="rr-start-box" data-rr-tour="builder-prompt" style={{ ...boxStyle(focused), ...styles.text }}>
					<div style={styles.folds}>
						{/* raw <textarea>: the shell has no multi-line text field */}
						<textarea
							ref={boxRef}
							aria-label="Describe what you want to build"
							aria-describedby={hintId}
							style={width > 0 && width < ROOMY_BOX_WIDTH ? { ...styles.textarea, minHeight: 113 } : styles.textarea}
							value={value}
							disabled={disabled}
							placeholder={disabled ? 'Connecting...' : (preview ?? 'Describe what you want to build')}
							onChange={(e) => {
								setValue(e.target.value);
								if (e.target.value === '') setPutAside('');
								setStartAsked(false);
							}}
							onFocus={() => setFocused(true)}
							onBlur={() => setFocused(false)}
							onKeyDown={(e) => {
								// Enter starts; Shift+Enter is a new line. Not mid-IME composition.
								if (sendsOnEnter(e)) {
									e.preventDefault();
									submit();
								}
							}}
						/>
						<Fold open={!!boxNotice} gap={BOX_GAP}>
							<p style={styles.notice}>{boxNotice}</p>
						</Fold>
						<Fold open={!!slotSetup && trayOpen} gap={BOX_GAP} bleed={BOX_PAD}>
							{slotSetup && <ConnectTray key={trayOpens} ref={trayRef} id={trayId} ask={trayAsk} setup={slotSetup} model={model} mediaStore={findAgentHost()?.media} disabled={disabled} bleed={BOX_PAD} narrow={width > 0 && width < PANES_MIN_WIDTH} onConnected={onConnected} onMediaPicked={() => reread(true)} onKind={setTrayKind} onBusy={onBusy} onClose={closeTray} />}
						</Fold>
					</div>
					<div style={styles.boxRow}>
						<span style={styles.hint}>
							<span id={hintId} style={styles.hintPart}>
								{missing ? needsText(missing) : used ? 'Change anything you like, then press Enter' : ''}
							</span>
							{missing && slotSetup && !(trayOpen && trayKind === missing) && (
								<span style={styles.hintPart}>
									<Button
										variant="ghost"
										small
										disabled={disabled || connectBusy}
										onClick={() => {
											setStartAsked(false);
											openTray(missing);
										}}
									>
										Choose one
									</Button>
								</span>
							)}
							{putAside && isIdea(value) && (
								<span style={styles.hintPart}>
									<Button
										variant="ghost"
										small
										disabled={disabled}
										onClick={() => {
											fill(putAside);
											setPutAside('');
										}}
									>
										Put my text back
									</Button>
								</span>
							)}
						</span>
						<span style={styles.boxEnd}>
							{slotSetup &&
								(ready ? (
									<StartModelMenu ref={chipRef} setup={slotSetup} model={model} text={chipText(slotSetup, chipBusy, turnModel.current(slotSetup))} trayOpen={trayOpen} trayId={trayId} busy={connectBusy} disabled={disabled} modelAllowed={modelAllowed} onPicked={() => boxRef.current?.focus()} onToggleTray={toggleTray} />
								) : (
									<ConnectChip ref={chipRef} text={chipText(slotSetup, chipBusy, turnModel.current(slotSetup))} open={trayOpen} trayId={trayId} ready={false} busy={chipBusy} disabled={disabled} onToggle={toggleTray} />
								))}
							<span style={styles.startButton}>
								<Button variant="primary" iconOnly ariaLabel="Start building" title="Start building" disabled={!canSend} onClick={submit}>
									<ArrowUp size={18} aria-hidden />
								</Button>
							</span>
						</span>
					</div>
				</div>
				</div>

				{/* until the apps are read the shelf keeps its place unseen, so no idea gives way to an app under the pointer */}
				<div ref={shelfRef} className={`${SHELF}${row ? ' is-row' : ''}`}>
					{apps && apps.length > 0 && (
						<ul data-rr-tour="builder-apps" className={STAGE_IN} aria-label="Your apps" style={placesOf(apps.length)}>
							{apps.map((app) => (
								<li key={app.folder}>
									<CardButton shelf label={`Open ${app.name}`} disabled={disabled} onPress={(e) => openApp(e, app)}>
										<ShelfCard name={app.name} text={app.description}>
											<AppPicture app={app} />
										</ShelfCard>
									</CardButton>
								</li>
							))}
						</ul>
					)}
					<ul data-rr-tour="builder-ideas" aria-label="Ideas to start from" style={placesOf(ideas.length)}>
						{ideas.map((idea) => {
							const { caption, prompt, Drawing } = idea;
							const needs = missingMedia(idea, media, mediaSettings);
							return (
								<li key={caption} data-hidden={apps ? undefined : ''} data-dim={dimmed ? '' : undefined} onMouseEnter={() => look(prompt)} onMouseLeave={lookAway} onFocus={() => look(prompt)} onBlur={lookAway}>
									{/* raw <button>: the shell Button draws its own frame */}
									<button type="button" className={SHELF_ITEM} data-used={used?.prompt === prompt ? '' : undefined} aria-label={`${caption}. ${needs ? `${needsText(needs)}. ` : ''}Puts this in the box: ${prompt}`} disabled={disabled} onClick={() => fill(prompt)}>
										{/* an idea that needs a model keeps the line's place while the models are read, so nothing under it moves */}
										<ShelfCard name={caption} text={needs ? needsText(needs) : apps?.length ? 'An idea to start from' : idea.needs && '\u00a0'}>
											<Drawing />
										</ShelfCard>
									</button>
								</li>
							);
						})}
					</ul>
				</div>
				<div style={styles.blank}>
					<CardButton disabled={disabled} onPress={openWizard}>
						<span style={styles.blankIcon}>
							<Plus size={12} aria-hidden />
						</span>
						Blank app
					</CardButton>
				</div>
			</div>
		</div>
	);
};

// =============================================================================
// THE HOST'S START SCREEN
// =============================================================================

/** The RocketRide app's AgentHost.startScreen: shown while the workspace is in Builder mode, read live from the prefs key useRocketMode reads. */
export function builderStartScreen(appId: string): AgentStartScreen {
	const store = appPrefsStore(appId);
	return {
		shown: () => rocketModeOf(store.get(ROCKET_MODE_KEY)) === 'builder',
		subscribe: (onChange) => store.subscribe(onChange),
		View: BuilderStart,
		leave: dropAndDock,
	};
}
