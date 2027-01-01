// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Builder mode's start screen: the empty view of an Agent conversation tab (AgentHost.startScreen). The box
 * sends the conversation's first message in place; a starting point fills the box; a card opens like a browser's
 * new tab page (openFromStart). One chip in the box's model slot opens a tray in the box drawing the shared model
 * panel (ConnectModelCard). Until the model the first turn will ask can answer, the chip says the step left and
 * Start opens the tray, the text staying in the box; once it can, the chip names the model, plain, and the tray
 * still opens from it to change the model or set the media models. Readiness
 * is read again when the person's connections change (the shell's connections store, which also reloads
 * when the window gets the focus), and when the window, the page or this screen gets the focus back. Coder
 * mode keeps the stock welcome.
 */

import React, { useCallback, useEffect, useId, useReducer, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { flushSync } from 'react-dom';
import { Plus } from 'lucide-react';
import { Button, commonStyles, getClient, useConnections } from 'shell';
import type { Documents } from 'shell';
import { AgentSession } from 'shared/modules/agent/agent';
import { findAgentHost, type AgentStartScreen, type AgentStartViewProps } from 'shared/modules/agent/host';
import { useAgentSessionState } from 'shared/modules/agent/agentStatus';
import { readModelSetup, type ModelSetup } from 'shared/modules/agent/modelEngine';
import { AppsIcon } from 'shared/components/icons/AppsIcon';
import { fillPromptBox } from 'shared/tools/agent/AgentConversation';
import { AgentMascot } from 'shared/tools/agent/AgentMascot';
import { getDocs } from '../../docs';
import { builderUri, findEditor } from '../../agent/userView';
import { openings } from './chatAbout';
import { appPrefsStore } from '../devtools/devToolPins';
import { ROCKET_MODE_KEY, rocketModeOf } from '../mode/rocketMode';
import { scanApps, type StoredApp } from '../preview/session/appStore';
import { setStartState } from '../tour/tourStops';
import { isStageOn, showsTarget } from '../mode/stagePlace';
import { focusFirstIn, mayMoveFocus } from 'shared/tools/agent/ModelPanel';
import { ConnectChip, ConnectTray, chipText } from './ConnectModelCard';
import { askedReady, readinessOf, type SetupRead, type TurnModel } from './readiness';

// =============================================================================
// STARTING POINTS
// =============================================================================

/** The starting points: each fills the prompt box with the start of a sentence, which the person finishes. */
export const STARTERS: ReadonlyArray<{ label: string; fill: string }> = [
	{ label: 'Build an app', fill: 'Build an app that ' },
	{ label: 'Build a dashboard', fill: 'Build a dashboard that ' },
	{ label: 'Build a chatbot', fill: 'Build a chatbot that ' },
];

/** Whether the box holds only a starting point's words: nothing to build yet, so Start waits for more. */
export const isBareStarter = (text: string): boolean => STARTERS.some((s) => s.fill.trim() === text.trim());

/** How many apps "Your apps" lists. */
const MAX_APPS = 3;

// =============================================================================
// STYLES
// =============================================================================

// Spacing is grid gaps or margins, never flex gap (Chrome 84 / Safari 14.1).
const styles: Record<string, CSSProperties> = {
	// Fills the empty thread and scrolls on its own when the pane is short.
	root: {
		alignSelf: 'stretch',
		width: '100%',
		overflowY: 'auto',
		display: 'flex',
		justifyContent: 'center',
	},
	column: {
		width: '100%',
		maxWidth: 680,
		margin: 'auto 0',
		padding: '32px 4px',
		display: 'grid',
		rowGap: 28,
	},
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
		minHeight: 72,
		resize: 'none',
		border: 'none',
		outline: 'none',
		background: 'transparent',
		color: 'var(--rr-text-primary)',
		fontFamily: 'inherit',
		fontSize: 14,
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
		marginRight: 12,
		marginTop: 6,
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
	},
	notice: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		margin: 0,
		fontSize: 12,
		color: 'var(--rr-text-primary)',
	},
	noticeText: { marginRight: 8 },
	label: { ...commonStyles.labelUppercase, letterSpacing: 0.4, marginBottom: 8 },
	// centred under the box and wrapping; each item's margin spaces them, taken back by the row's own
	starters: {
		display: 'flex',
		flexWrap: 'wrap',
		justifyContent: 'center',
		margin: '-16px -4px -4px',
	},
	starter: { margin: 4 },
	starterIcon: { display: 'inline-flex', marginRight: 6, color: 'var(--rr-brand)' },
	apps: {
		display: 'grid',
		gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))',
		gap: 10,
	},
	appBody: {
		display: 'grid',
		gridTemplateColumns: 'auto minmax(0, 1fr)',
		alignItems: 'center',
		columnGap: 10,
		textAlign: 'left',
		minWidth: 0,
	},
	icon: {
		display: 'flex',
		color: 'var(--rr-brand)',
		marginBottom: 2,
	},
	cardTitle: {
		fontSize: 12,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
	},
	cardText: {
		fontSize: 12,
		lineHeight: 1.45,
		color: 'var(--rr-text-secondary)',
	},
};

/** A card's look, its border following the hover; a starter is drawn as a small ghost button. */
const cardButtonStyle = (hovered: boolean, starter?: boolean): CSSProperties => ({
	margin: 0,
	borderWidth: 1,
	borderStyle: 'solid',
	borderColor: hovered ? 'var(--rr-border-hover)' : 'var(--rr-border)',
	font: 'inherit',
	cursor: 'pointer',
	...(starter ? { display: 'inline-flex', alignItems: 'center', height: 26, padding: '0 11px', borderRadius: 6, background: 'transparent', color: 'var(--rr-text-primary)', fontSize: 11, fontWeight: 400, whiteSpace: 'nowrap' } : { display: 'block', width: '100%', padding: 16, borderRadius: 10, background: 'var(--rr-bg-card)', color: 'inherit', textAlign: 'left' }),
});

/**
 * The prompt box: the focus ring moves to the frame around the textarea and its row. The outline is
 * drawn only while focused, so forced colors (High Contrast) show it as a change on focus.
 */
const boxStyle = (focused: boolean): CSSProperties => ({
	display: 'grid',
	rowGap: 8,
	padding: 14,
	borderRadius: 14,
	background: 'var(--rr-bg-card)',
	border: `1px solid ${focused ? 'var(--rr-border-focus)' : 'var(--rr-border-input)'}`,
	boxShadow: 'var(--rr-shadow-idle)',
	outline: focused ? '2px solid var(--rr-border-focus)' : 'none',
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
 * The middle button is read from mouseup, since Safari 13 has no auxclick (and no click for it either).
 */
const CardButton: React.FC<{ label?: string; onPress: (e: React.MouseEvent) => void; disabled?: boolean; starter?: boolean; children: React.ReactNode }> = ({ label, onPress, disabled, starter, children }) => {
	const [hovered, setHovered] = useState(false);
	const middleDown = useRef(false);
	return (
		// raw <button>: the shell Button (and Card) hands onClick no MouseEvent and passes no onMouseDown or onMouseUp, so Cmd/Ctrl and the middle button cannot be read
		<button
			type="button"
			aria-label={label}
			disabled={disabled}
			style={{ ...cardButtonStyle(hovered && !disabled, starter), ...(disabled ? { cursor: 'default', opacity: 0.6 } : undefined) }}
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
 * answer lands.
 */
function useModelRead(disabled: boolean, stopRereads: React.MutableRefObject<boolean>, connecting: React.MutableRefObject<boolean>): { read: 'reading' | 'failed' | ModelSetup; reread: (force: boolean) => void } {
	const [read, setRead] = useState<'reading' | 'failed' | ModelSetup>('reading');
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

	return { read, reread };
}

const CHECK_FAILED = 'Could not check your models.';
const connected = (provider: string): string => `Connected to ${provider}.`;
const NEEDS_MODEL = 'Connect a model to start.';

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
	const { read, reread } = useModelRead(disabled, stopRereads, connecting);
	// step: the person's connections and the connection types, from the shell's one store: a change (a key
	// added, a connection fixed, disabled or deleted elsewhere, the store's reload on focus) reads the models
	// again, after ready too, so a connection that stops serving brings the chip back
	const { connections, status: connectionsStatus, refresh: refreshConnections } = useConnections();
	useEffect(() => {
		if (!connecting.current) reread(false);
	}, [connections, reread]);
	// step: the tray's panel tells from the connection types which providers a key alone connects; until they are read nothing is checked
	const setupRead: 'reading' | 'failed' | SetupRead = typeof read !== 'object' ? read : connectionsStatus === 'loading' ? 'reading' : { setup: read, typesRead: connectionsStatus === 'ready' };
	const readiness = readinessOf(setupRead, turnModel.current);
	const ready = readiness.kind === 'ready';
	const trayRef = useRef<HTMLElement>(null);
	const chipRef = useRef<HTMLButtonElement>(null);
	const trayId = useId();
	const focusTray = useRef(false);
	const [trayOpen, setTrayOpen] = useState(false);
	stopRereads.current = ready;
	const [announce, setAnnounce] = useState('');

	// the conversation's model changed (a pick, a typed name): draw again; readiness follows from the last read
	const [, redraw] = useReducer((n: number) => n + 1, 0);
	useEffect(() => AgentSession.loaded(sessionId)?.subscribe(redraw), [sessionId]);

	/** Opens the tray; its first control takes the focus once it is drawn. */
	const openTray = (): void => {
		focusTray.current = true;
		setTrayOpen(true);
	};
	/** Closes the tray (never while a connect runs); the focus goes back to the chip, not to the page. */
	const closeTray = (): void => {
		if (connecting.current) return;
		if (mayMoveFocus(trayRef.current)) chipRef.current?.focus();
		focusTray.current = false;
		setTrayOpen(false);
	};
	const toggleTray = (): void => {
		if (trayOpen) closeTray();
		else openTray();
	};

	const canSend = !disabled && value.trim().length > 0 && !isBareStarter(value);
	// with no model, Start opens the tray and the text stays in the box; the thread asks for one when the models could not be read
	const submit = () => {
		if (!canSend) return;
		if (readiness.kind === 'connect') {
			setAnnounce(NEEDS_MODEL);
			openTray();
			return;
		}
		onSend(value.trim());
		sent.current = true;
		setValue('');
		draft?.set('');
	};

	useEffect(() => {
		if (!focusTray.current || !trayOpen || !trayRef.current) return;
		focusTray.current = false;
		focusFirstIn(trayRef.current);
	});

	// the tray closes as the model becomes able to answer, and opens again from the chip while it can; it stays
	// through a failed check, so a Retry finds it as it was
	useEffect(() => {
		if (ready) setTrayOpen(false);
	}, [ready]);
	// the setup the chip and the tray are drawn over: the card's while a model is to connect, the last read once one can answer
	const slotSetup = readiness.kind === 'connect' ? readiness.setup : ready && typeof read === 'object' ? read : null;

	const rootRef = useRef<HTMLDivElement>(null);
	const focusBox = useRef(false);
	// the box is to take the focus as soon as it is drawn: it is not drawn while the tray is open, and a box that
	// is not drawn cannot be focused, so the focus is handed over by the effect that follows the tray's closing
	const focusWanted = useRef(false);
	// the chip showed since the model was last ready: a read of its own that makes it ready is announced too
	const chipShown = useRef(false);
	if (readiness.kind === 'connect') chipShown.current = true;
	const lastRead = useRef(setupRead);
	lastRead.current = setupRead;
	const onConnected = (provider: string): void => {
		setAnnounce(connected(provider));
		reread(true);
		// step: a pick in a tray opened while the model could already answer (to change it): the tray closes and the box
		// takes the focus at once, as the chat's model popup does; before that, the ready effect below does both once the
		// read says the model can answer
		if (ready) {
			// whether the focus is the tray's to give is asked now, while the tray is still there to ask
			if (!sent.current && mayMoveFocus(trayRef.current)) focusWanted.current = true;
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
		if (!viaTray) {
			if (!wasShown) return;
			const provider = typeof lastRead.current === 'object' ? askedReady(lastRead.current.setup, turnModel.current) : undefined;
			setAnnounce(provider ? connected(provider.title) : 'A model is connected.');
			// on view: the screen itself, not the box, which is not drawn while the tray is open and takes the focus when it closes
			if (!rootRef.current || rootRef.current.getClientRects().length === 0) return;
		}
		if (!sent.current && boxRef.current && mayMoveFocus(trayRef.current)) focusWanted.current = true;
	}, [ready]);

	const width = useWidth(rootRef);
	const narrow = width > 0 && width < 420;

	// step: the first Builder tour waits until this screen is on view (a tab kept behind another has no width)
	// and has settled: connected, its models read (or failed) and its apps read
	const tourState = width <= 0 ? null : !disabled && readiness.kind !== 'reading' && apps !== null ? 'settled' : 'loading';
	const [token] = useState(() => ({}));
	useEffect(() => {
		setStartState(token, tourState);
		return () => setStartState(token, null);
	}, [token, tourState]);

	/** A starting point fills the box and puts the cursor at its end; the person finishes the sentence and sends it. Text they typed is kept. */
	const fill = (starter: string) => {
		// the box is not drawn while the tray is open: close the tray first, drawn at once, so the box can take the text and the cursor
		if (trayOpen) flushSync(closeTray);
		// at once: a frame later the key pressed next would still press the button
		if (boxRef.current) fillPromptBox(boxRef.current, value.trim() === '' || isBareStarter(value) ? starter : value);
	};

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

	// the tray is drawn only once the model setup has been read
	const trayShown = Boolean(slotSetup) && trayOpen;
	// the focus handed to the box (focusWanted) is taken once the box is drawn: at once when no tray is open, and
	// after the tray has closed when one was. Declared after the effects that ask for it, so it runs after them
	useEffect(() => {
		if (!focusWanted.current || trayShown) return;
		focusWanted.current = false;
		if (!sent.current) boxRef.current?.focus();
	}, [trayShown, ready]);

	return (
		<div ref={rootRef} style={styles.root} onFocus={onFocusIn}>
			<div style={styles.column}>
				<div style={styles.hero}>
					<p role="status" style={commonStyles.srOnly}>
						{readiness.kind === 'failed' ? CHECK_FAILED : announce}
					</p>
					<AgentMascot state={mascotState} size={narrow ? 60 : 80} zoom={1.25} />
					<h1 style={styles.title}>What do you want to build?</h1>
				</div>

				{readiness.kind === 'failed' && !disabled && (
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
				)}
				<div data-rr-tour="builder-prompt" style={boxStyle(focused)}>
					{/* raw <textarea>: the shell has no multi-line text field. While the
					    connection tray is open the box is the tray's: the prompt is kept
					    (its text and its place in the page) but not drawn, so the screen
					    asks for one thing at a time. */}
					<textarea
						ref={boxRef}
						aria-label="Describe what you want to build"
						aria-describedby={hintId}
						style={trayShown ? { ...styles.textarea, display: 'none' } : styles.textarea}
						value={value}
						disabled={disabled}
						placeholder={disabled ? 'Connecting...' : 'Describe what you want to build'}
						onChange={(e) => setValue(e.target.value)}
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
					{slotSetup && trayOpen && <ConnectTray ref={trayRef} id={trayId} setup={slotSetup} model={model} mediaStore={findAgentHost()?.media} disabled={disabled} narrow={narrow} onConnected={onConnected} onMediaPicked={() => reread(true)} onBusy={onBusy} onClose={closeTray} />}
					<div style={styles.boxRow}>
						<span id={hintId} style={trayShown ? { ...styles.hint, visibility: 'hidden' } : styles.hint}>
							Enter to start · Shift+Enter for a new line
						</span>
						<span style={styles.boxEnd}>
							{slotSetup && <ConnectChip ref={chipRef} text={chipText(slotSetup, connectBusy, turnModel.current(slotSetup))} open={trayOpen} trayId={trayId} ready={ready} busy={connectBusy} disabled={disabled} onToggle={toggleTray} />}
							<span style={styles.startButton}>
								<Button variant="primary" disabled={!canSend} onClick={submit}>
									Start building
								</Button>
							</span>
						</span>
					</div>
				</div>

				<div data-rr-tour="builder-ideas" role="group" aria-label="Starting points" style={styles.starters}>
					{STARTERS.map(({ label, fill: text }) => (
						<span key={label} style={styles.starter}>
							{/* Not while a connect is being saved: the tray cannot close then (closeTray), so the box a starting point fills would stay undrawn */}
							<Button variant="ghost" small disabled={disabled || connectBusy} onClick={() => fill(text)}>
								{label}
							</Button>
						</span>
					))}
					<span style={styles.starter}>
						<CardButton starter disabled={disabled} onPress={openWizard}>
							<span style={styles.starterIcon}>
								<Plus size={12} aria-hidden />
							</span>
							Blank app
						</CardButton>
					</span>
				</div>

				{apps && apps.length > 0 && (
					<div data-rr-tour="builder-apps">
						<div style={styles.label}>Your apps</div>
						<div style={styles.apps}>
							{apps.map((app) => (
								<CardButton key={app.folder} label={`Open ${app.name}`} disabled={disabled} onPress={(e) => openApp(e, app)}>
									<span style={styles.appBody}>
										<span style={styles.icon}>
											<AppsIcon size={16} />
										</span>
										<span style={{ display: 'block', minWidth: 0 }}>
											<span style={{ ...styles.cardTitle, ...commonStyles.textEllipsis, display: 'block' }}>{app.name}</span>
											{app.description && <span style={{ ...styles.cardText, ...commonStyles.textEllipsis, display: 'block' }}>{app.description}</span>}
										</span>
									</span>
								</CardButton>
							))}
						</div>
					</div>
				)}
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
	};
}
