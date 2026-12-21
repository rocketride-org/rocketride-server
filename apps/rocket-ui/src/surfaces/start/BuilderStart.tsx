// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Builder mode's start screen: the empty state of an Agent conversation tab.
 *
 * It is not a page of its own. A new conversation (`tool:agent/<id>`) draws it
 * in place of its empty thread while the workspace is in Builder mode, through
 * AgentHost.startScreen, so the start screen always lives in a document tab:
 * - the prompt box sends this conversation's first message, and the thread
 *   replaces the start screen in the same tab (the same session, in place);
 * - a starting point ("Build an app") fills the prompt box with the start of a
 *   sentence and puts the cursor at its end (it sends nothing by itself, and
 *   Start stays off until the sentence goes on);
 * - "Blank app" opens the New App wizard (`tool:apps/newapp`) and an app under
 *   "Your apps" opens its App Builder (`tool:apps/<id>`), as the Apps list does.
 *   Like a browser's new tab page: a plain click replaces this start tab
 *   while the session is empty (no draft), or focuses the app's tab when it is
 *   already open; Cmd/Ctrl-click or a middle-click (or any click once the box
 *   holds a draft or the first message is sent) opens it in a new tab behind
 *   and keeps the start tab, and changes nothing when it is already open.
 *   While disconnected, the starting points and cards are disabled.
 *
 * - While the model the first turn will ask cannot answer (by the turn's own rule: its provider must be
 *   reachable with a connection chosen for its agent), a connect chip takes the model picker's place in
 *   the box's bottom row (ConnectChip). It opens a tray inside the box (ConnectTray): what the person
 *   already has, one press each, then a provider, a key and Connect. The box is never blocked: a prompt
 *   sent then is kept (per conversation, so a mode switch keeps it), the tray opens and takes the focus,
 *   and the prompt goes out by itself once a provider is connected; the tray then folds and the chip
 *   becomes the picker again. A read that could not check the models is
 *   not ready: it says so, keeps the prompt and offers to try again. Nothing pushes a connection change,
 *   so readiness is read again when the window or this screen gets the focus back, and when the page
 *   shows again, at most once per return and not once a model is ready with nothing kept.
 *
 * Coder mode keeps the conversation's stock welcome: shown() reads the mode
 * live, so a mode switch swaps the empty state and closes nothing.
 */

import React, { useCallback, useEffect, useId, useReducer, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { AppWindow, Plus } from 'lucide-react';
import { Button, getClient } from 'shell';
import type { Documents, DocumentsState } from 'shell';
import { AgentSession } from 'shared/modules/agent/agent';
import type { AgentStartScreen, AgentStartViewProps } from 'shared/modules/agent/host';
import { useAgentSessionState } from 'shared/modules/agent/agentStatus';
import { readKeyFields } from 'shared/modules/agent/connectModel';
import type { ModelChoice } from 'shared/modules/agent/model';
import { readModelSetup, type ModelSetup } from 'shared/modules/agent/modelEngine';
import { AgentMascot } from 'shared/tools/agent/AgentMascot';
import { getDocs } from '../../docs';
import { builderUri } from '../../agent/userView';
import { appPrefsStore } from '../devtools/devToolPins';
import { ROCKET_MODE_KEY, rocketModeOf } from '../mode/rocketMode';
import { scanApps, type StoredApp } from '../preview/session/appStore';
import { ConnectChip, ConnectTray, KEPT_LINE, chipText, focusFirstIn, mayMoveFocus } from './ConnectModelCard';
import { KeptPrompt } from './keptPrompt';
import { ReadGate, readinessOf, showsPicker, type Readiness, type SetupRead } from './readiness';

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
		// grid, not flex gap: flexbox gap needs Chrome 84 and Safari 14.1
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
	// wraps in a narrow pane: the hint above, the picker and the button below, at the right. The rows'
	// space is the items' top margin taken back by the row's own (flexbox gap needs Chrome 84 and Safari 14.1)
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
	// a margin, not flex gap: flexbox gap needs Chrome 84 and Safari 14.1
	startButton: {
		marginLeft: 8,
	},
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
	noticeText: {
		marginRight: 8,
	},
	// read by screen readers only: what changed (a model connected, a check that failed)
	announcer: {
		position: 'absolute',
		width: 1,
		height: 1,
		margin: -1,
		padding: 0,
		overflow: 'hidden',
		clip: 'rect(0 0 0 0)',
		whiteSpace: 'nowrap',
		border: 0,
	},
	label: {
		fontSize: 11,
		fontWeight: 600,
		letterSpacing: 0.4,
		textTransform: 'uppercase',
		color: 'var(--rr-text-secondary)',
		marginBottom: 8,
	},
	// centred under the box and wrapping; each item's margin spaces them, taken back by the row's own
	// (flexbox gap needs Chrome 84 and Safari 14.1)
	starters: {
		display: 'flex',
		flexWrap: 'wrap',
		justifyContent: 'center',
		margin: '-16px -4px -4px',
	},
	starter: {
		margin: 4,
	},
	starterIcon: {
		display: 'inline-flex',
		marginRight: 6,
		color: 'var(--rr-brand)',
	},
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
	ellipsis: {
		overflow: 'hidden',
		textOverflow: 'ellipsis',
		whiteSpace: 'nowrap',
	},
};

/** A card that is a real <button>, so a click's modifier keys and the middle button can be read. */
const cardButtonStyle = (hovered: boolean): CSSProperties => ({
	display: 'block',
	width: '100%',
	padding: 16,
	margin: 0,
	borderRadius: 8,
	borderWidth: 1,
	borderStyle: 'solid',
	borderColor: hovered ? 'var(--rr-border-hover)' : 'var(--rr-border)',
	background: 'var(--rr-bg-paper)',
	color: 'inherit',
	font: 'inherit',
	textAlign: 'left',
	cursor: 'pointer',
});

/** A card button drawn as a starting point: the size and look of a small ghost button. */
const starterButtonStyle = (hovered: boolean): CSSProperties => ({
	display: 'inline-flex',
	alignItems: 'center',
	height: 26,
	padding: '0 11px',
	margin: 0,
	borderRadius: 6,
	borderWidth: 1,
	borderStyle: 'solid',
	borderColor: hovered ? 'var(--rr-border-hover)' : 'var(--rr-border)',
	background: 'transparent',
	color: 'var(--rr-text-primary)',
	font: 'inherit',
	fontSize: 11,
	fontWeight: 400,
	whiteSpace: 'nowrap',
	cursor: 'pointer',
});

/**
 * The prompt box: the focus ring moves to the frame around the textarea and its row. The outline is
 * drawn only while focused, so forced colors (High Contrast) show it as a change on focus.
 */
const boxStyle = (focused: boolean): CSSProperties => ({
	display: 'grid',
	rowGap: 8,
	padding: 12,
	borderRadius: 10,
	background: 'var(--rr-bg-input)',
	border: `1px solid ${focused ? 'var(--rr-border-focus)' : 'var(--rr-border-input)'}`,
	boxShadow: 'var(--rr-shadow-idle)',
	outline: focused ? '2px solid var(--rr-border-focus)' : 'none',
	outlineOffset: -1,
});

// =============================================================================
// NAVIGATION (the start tab is a browser's new tab page)
// =============================================================================

/** Where an editor sits. */
interface Placed {
	groupId: string;
	editorId: string;
	index: number;
}

/** The first editor whose document matches, the active group's first. */
function findEditor(state: DocumentsState, match: (uri: string) => boolean): Placed | null {
	const found = Object.values(state.groups).flatMap((group) => group.editorIds.flatMap((editorId, index) => (match(state.editors[editorId]?.documentUri ?? '') ? [{ groupId: group.id, editorId, index }] : [])));
	return found.find((p) => p.groupId === state.activeGroupId) ?? found[0] ?? null;
}

/** The New App wizard's document. */
const WIZARD_URI = 'tool:apps/newapp';

/**
 * Does the open document `docUri` show the target `uri`? An app (`tool:apps/<id>`) also matches its
 * by-folder tab (`tool:apps/<id>/<folder>`), as the agent opens it. The wizard matches only itself, so
 * it never matches the by-folder tab of an app whose id is `newapp`.
 *
 * @param uri - The document to open.
 * @param docUri - An open editor's document.
 */
export function showsTarget(uri: string, docUri: string): boolean {
	if (docUri === uri) return true;
	return uri.startsWith('tool:apps/') && uri !== WIZARD_URI && docUri.startsWith(`${uri}/`);
}

/** Focuses the editor `editorId` wherever it now sits (a no-op when it is gone). */
function focusEditor(docs: Pick<Documents, 'getState' | 'setActiveEditor'>, editorId: string): void {
	const state = docs.getState();
	for (const group of Object.values(state.groups)) {
		const index = group.editorIds.indexOf(editorId);
		if (index >= 0) {
			docs.setActiveEditor(group.id, index);
			return;
		}
	}
}

/**
 * Opens `uri` from the start tab of conversation `sessionId`.
 * - In place (`newTab` false): focus the document's tab when it is open (for an app, also its by-folder
 *   tab `<uri>/<folder>`), else open it in the start tab's group; then close the start tab and focus the
 *   document's tab again, since closing a tab can move the group's active index. Documents appends a new
 *   tab, so the slot is exact when the start tab is its group's last (the startup case).
 * - New tab: when the document is already open nothing changes; otherwise it opens behind, and the start
 *   tab keeps the focus.
 *
 * @param docs - The editor area.
 * @param sessionId - The start tab's conversation (`tool:agent/<sessionId>`).
 * @param uri - The document to open.
 * @param label - Its tab label.
 * @param newTab - Keep the start tab (Cmd/Ctrl/middle click, or the session is no longer empty).
 */
export function openFromStart(docs: Pick<Documents, 'getState' | 'openStaticDocument' | 'closeEditor' | 'setActiveEditor'>, sessionId: string, uri: string, label: string, newTab: boolean): void {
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
	if (!start) return;
	if (newTab) {
		// behind: the start tab keeps the focus
		focusEditor(docs, start.editorId);
		return;
	}
	const target = open?.editorId ?? findEditor(docs.getState(), (u) => u === uri)?.editorId;
	docs.closeEditor(start.editorId);
	if (target) focusEditor(docs, target);
}

/** Did this click ask for a new tab (Cmd/Ctrl-click, middle-click)? */
export const wantsNewTab = (e: React.MouseEvent): boolean => e.metaKey || e.ctrlKey || e.button === 1;

/**
 * Does a card click open behind and keep the start tab? On request (Cmd/Ctrl/middle), or once the
 * session is no longer empty: the box holds a draft, or its first message has been sent.
 *
 * @param e - The click.
 * @param sent - The first message has been sent from the start screen.
 * @param draft - The box's text.
 */
export const opensBehind = (e: React.MouseEvent, sent: boolean, draft: string): boolean => wantsNewTab(e) || sent || draft.trim().length > 0;

/**
 * Does this keydown send the prompt? Enter without Shift, and not the Enter that commits an IME
 * candidate: Safari reports that one with `isComposing` false, so keyCode 229 is checked too.
 *
 * @param e - The keydown, as React hands it to the textarea.
 */
export const sendsOnEnter = (e: Pick<React.KeyboardEvent, 'key' | 'shiftKey' | 'keyCode'> & { nativeEvent: { isComposing?: boolean } }): boolean => e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229;

/**
 * A card's click handler that runs `onPress` once the click is done. The click reaches the pane first,
 * which makes that pane the active one, so a start tab split into two panes opens in the pane clicked;
 * and a pane the press closes is gone only after its own handler ran, never before.
 *
 * @param onPress - What the card does.
 */
export const afterTheClick =
	(onPress: (e: React.MouseEvent) => void) =>
	(e: React.MouseEvent): void => {
		void Promise.resolve().then(() => onPress(e));
	};

/**
 * A clickable card as a real button: a plain or Cmd/Ctrl click, and a middle-click, all reach `onPress`.
 * The middle button is read from mouseup, since Safari 13 has no auxclick (and no click for it either).
 */
const CardButton: React.FC<{ label?: string; onPress: (e: React.MouseEvent) => void; disabled?: boolean; starter?: boolean; children: React.ReactNode }> = ({ label, onPress, disabled, starter, children }) => {
	const [hovered, setHovered] = useState(false);
	const middleDown = useRef(false);
	return (
		<button
			type="button"
			aria-label={label}
			disabled={disabled}
			style={{ ...(starter ? starterButtonStyle : cardButtonStyle)(hovered && !disabled), ...(disabled ? { cursor: 'default', opacity: 0.6 } : undefined) }}
			onMouseEnter={() => setHovered(true)}
			onMouseLeave={() => {
				setHovered(false);
				middleDown.current = false;
			}}
			onClick={afterTheClick(onPress)}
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

/**
 * Whether the model this conversation's first turn will ask can answer now, read fresh on mount, on
 * reconnect, after a connect, on Retry, and when the window, the page or this screen gets the focus
 * back. A read asked for by an event is skipped while one runs, just after one, and once the model is
 * ready with nothing kept (`settled`); a failed one keeps what the last good read showed. Only the
 * newest read lands, and none that was in flight when the connection went away.
 *
 * @param turnModel - The model the turn would ask among a setup's providers; read through a ref, so the newest is used.
 * @param hasModel - The host gives the conversation's model; one that does not never shows the connect chip.
 * @param disabled - Nothing can be read while disconnected.
 * @param settled - Whether event reads can stop: ready, and no prompt waits.
 * @param connecting - A connect from the tray runs: event reads wait, since its provider is chosen before its key is checked.
 * @returns What was read, and `reread` (force: start it whatever runs or just ran).
 */
function useModelRead(turnModel: React.MutableRefObject<(setup: ModelSetup) => ModelChoice | undefined>, hasModel: boolean, disabled: boolean, settled: React.MutableRefObject<boolean>, connecting: React.MutableRefObject<boolean>): { read: 'reading' | 'failed' | SetupRead; reread: (force: boolean) => void } {
	const [read, setRead] = useState<'reading' | 'failed' | SetupRead>('reading');
	const [gate] = useState(() => new ReadGate());
	const reread = useCallback(
		(force: boolean) => {
			if (!hasModel || disabled) return;
			const id = gate.begin(force);
			if (id === null) return;
			void (async () => {
				const setup = await readModelSetup(getClient);
				let next: 'failed' | SetupRead = 'failed';
				if (setup) {
					// step: the key fields matter only while the connect chip shows
					const asked = turnModel.current(setup);
					const ready = !!asked && setup.ready.some((provider) => provider.id === asked.provider);
					const c = getClient();
					next = { setup, keyFields: ready ? undefined : c ? await readKeyFields(c, setup.providers) : null };
				}
				if (!gate.end(id)) return;
				// step: an event's read that failed keeps what the last good one showed (a wake from sleep with
				// the socket not yet back); an asked-for one says it failed
				setRead((prev) => (next === 'failed' && !force && typeof prev === 'object' ? prev : next));
			})();
		},
		[hasModel, disabled, gate, turnModel]
	);

	// step: on mount and on reconnect; a lost connection drops every read in flight and starts over
	useEffect(() => {
		if (disabled) {
			gate.drop();
			setRead('reading');
			return;
		}
		reread(true);
	}, [disabled, gate, reread]);
	useEffect(() => {
		const onEvent = (): void => {
			if (!settled.current && !connecting.current) reread(false);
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
	}, [reread, settled, connecting]);

	return { read, reread };
}

/** What the start screen says when the models could not be checked. */
export const CHECK_FAILED = 'Could not check your models.';

/** What it says while a prompt waits for the first check. */
export const CHECKING = 'Checking your models...';

/**
 * The hand-off once a provider connected from the tray is ready: the box takes the focus, unless the
 * first prompt went out (the composer takes it) or the focus is where the person put it while it
 * connected. Only a focus that is nowhere (it went with the tray) or still in the tray moves.
 *
 * @param box - The prompt box.
 * @param card - The connect tray, null once it is gone.
 * @param sent - The first prompt went out.
 * @param doc - The document; the page's own by default.
 */
export function focusBoxAfterConnect(box: HTMLElement | null, card: Element | null, sent: boolean, doc: Document = document): void {
	if (!sent && box && mayMoveFocus(card, doc)) box.focus();
}

/** What the start screen announces once a provider is connected. */
export const connectedText = (provider: string): string => `Connected to ${provider}.`;

/** What the start screen announces when its model turns ready by a read of its own and the provider cannot be named. */
export const MODEL_READY = 'A model is connected.';

/**
 * What the start screen announces when its model turns ready by a read of its own (back from Settings,
 * the window's focus): the provider the turn will ask, by name.
 *
 * @param read - What was read.
 * @param turnModel - The model the turn would ask among a setup's providers.
 * @returns The announcement.
 */
export function modelReadyText(read: 'reading' | 'failed' | SetupRead, turnModel: (setup: ModelSetup) => ModelChoice | undefined): string {
	if (typeof read !== 'object') return MODEL_READY;
	const asked = turnModel(read.setup);
	const provider = asked && read.setup.ready.find((p) => p.id === asked.provider);
	return provider ? connectedText(provider.title) : MODEL_READY;
}

/**
 * What the start screen does once its model turns ready. The chip and the tray fold, and the focus they
 * had goes to the box (focusBoxAfterConnect decides whether it may). A connect from the tray has already
 * said so; a model that turned ready by a read of its own while the chip showed is said here, and its
 * focus moves only while the box is on view (the read can come while another screen shows). A model
 * that was ready all along (a first read, a reconnect) does nothing.
 *
 * @param viaTray - A connect from the tray made it ready.
 * @param chipShown - The connect chip was on screen since the model was last ready.
 * @param said - What to announce for a read of its own.
 * @param boxOnView - The prompt box is laid out on the page.
 * @returns Whether the box may take the focus, and what to announce (null: nothing new).
 */
export function readyHandOff(viaTray: boolean, chipShown: boolean, said: string, boxOnView: boolean): { focus: boolean; announce: string | null } {
	if (viaTray) return { focus: true, announce: null };
	if (!chipShown) return { focus: false, announce: null };
	return { focus: boxOnView, announce: said };
}

/** The mascot's size: full in a pane wide enough, smaller in a narrow one; the zoom keeps the face and its reactions at both. */
export const mascotSizeFor = (paneWidth: number): { size: number; zoom: number } => (paneWidth > 0 && paneWidth < NARROW_PANE ? { size: 60, zoom: 1.25 } : { size: 80, zoom: 1.25 });

/** Below this width (px) the start screen's pane is narrow. */
const NARROW_PANE = 420;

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

/**
 * The start screen of one empty conversation.
 *
 * @param props - {@link AgentStartViewProps}.
 */
export const BuilderStart: React.FC<AgentStartViewProps> = ({ sessionId, disabled, draft, onSend, model, onWaiting }) => {
	// step: the box holds the conversation's draft, so a mode switch or a layout change keeps the text
	const [value, setValue] = useState(() => draft?.get() ?? '');
	const [focused, setFocused] = useState(false);
	// The Ringlet shows this conversation's own state: 'listening' while the box holds text, and so on
	const mascotState = useAgentSessionState(sessionId);
	const hintId = useId();
	const [apps, setApps] = useState<StoredApp[] | null>(null);
	const boxRef = useRef<HTMLTextAreaElement>(null);
	useEffect(() => draft?.set(value), [draft, value]);

	// step: once the first message is handed over (its send is deferred, so the start screen stays up until it lands)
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

	// step: whether the model the turn will ask can answer; while it cannot, the connect chip shows and a prompt waits for one
	const turnModel = useRef<(setup: ModelSetup) => ModelChoice | undefined>(() => undefined);
	turnModel.current = (setup) => {
		// The turn's own rule, on the conversation's own wanted models (AgentSession.readyModel)
		const session = AgentSession.loaded(sessionId);
		return session ? session.readyModel(setup.ready, setup.reachable) : model?.pick(setup.ready, setup.reachable);
	};
	const settled = useRef(false);
	// step: while the tray connects, its provider is chosen before its key is checked: a read then would call
	// it ready and send a kept prompt on a key that may yet be refused, so only the connect's own reread counts
	const connecting = useRef(false);
	const [connectBusy, setConnectBusy] = useState(false);
	const onBusy = useCallback((busy: boolean) => {
		connecting.current = busy;
		setConnectBusy(busy);
	}, []);
	const { read, reread } = useModelRead(turnModel, model !== undefined, disabled, settled, connecting);
	const readiness: Readiness = model ? readinessOf(read, turnModel.current) : { kind: 'ready' };
	const ready = readiness.kind === 'ready';
	const trayRef = useRef<HTMLElement>(null);
	const chipRef = useRef<HTMLButtonElement>(null);
	const trayId = useId();
	const focusTray = useRef(false);
	const onSendRef = useRef(onSend);
	onSendRef.current = onSend;
	const draftRef = useRef(draft);
	draftRef.current = draft;
	// step: the box clears only once the send has taken the text: if it throws, the prompt stays. What is
	// kept is the conversation's, so a start screen drawn again (a mode switch) finds it still waiting
	const [kept] = useState(
		() =>
			new KeptPrompt(sessionId, (text) => {
				onSendRef.current(text);
				sent.current = true;
				setValue('');
				draftRef.current?.set('');
			})
	);
	const [waiting, setWaiting] = useState(() => kept.text !== null);
	// step: the connect tray; a start screen drawn again with a prompt still kept (a mode switch) opens it again
	const [trayOpen, setTrayOpen] = useState(() => kept.text !== null);

	// step: the conversation shows that it needs the person while a prompt waits for a model
	// a block, not an arrow's value: whatever the host's callback returns must not reach React as a cleanup
	useEffect(() => {
		onWaiting?.(waiting);
	}, [onWaiting, waiting]);
	useEffect(() => () => onWaiting?.(false), [onWaiting]);
	settled.current = ready && kept.text === null;

	// step: the conversation's model changed (a name typed in the picker, a pick): the rule is read again
	const [, redraw] = useReducer((n: number) => n + 1, 0);
	useEffect(() => {
		const session = AgentSession.loaded(sessionId);
		if (!session) return;
		return session.subscribe(() => {
			redraw();
			reread(true);
		});
	}, [sessionId, reread]);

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
	const submit = () => {
		if (!canSend) return;
		const outcome = kept.submit(value.trim(), ready);
		if (outcome !== 'kept') return;
		// step: no model yet: the prompt stays in the box and waits, and the tray opens and takes the focus once it shows
		setWaiting(true);
		openTray();
	};

	// step: the tray that opens takes the focus once it is drawn (its first one-press button, else its key field)
	useEffect(() => {
		if (!focusTray.current || !trayOpen || !trayRef.current) return;
		focusTray.current = false;
		focusFirstIn(trayRef.current);
	});

	// step: once a model is ready the tray folds; it stays through a failed check, so a Retry finds it as it was
	useEffect(() => {
		if (ready) setTrayOpen(false);
	}, [ready]);

	// step: a model became ready while a prompt waited: it goes out by itself
	useEffect(() => {
		if (!ready || disabled) return;
		if (kept.ready() !== null) setWaiting(false);
	}, [ready, disabled, kept]);

	// step: editing the box after the prompt was kept changes what goes out; clearing it sends nothing
	useEffect(() => {
		kept.edited(value.trim());
		if (kept.text === null) setWaiting(false);
	}, [kept, value]);

	// step: a provider was connected from the tray: it is announced, and once the model is ready the focus
	// goes back to the box, unless a prompt that waited went out or the person went elsewhere meanwhile
	const [announce, setAnnounce] = useState('');
	const focusBox = useRef(false);
	// step: the chip showed since the model was last ready. A model can also turn ready by a read of its own
	// (back from Settings, the window's focus): the chip and the tray fold all the same and take the focus
	// with them, so that is handed to the box and announced too
	const chipShown = useRef(false);
	if (readiness.kind === 'connect') chipShown.current = true;
	// what was read last, for the hand-off below: only the ready transition starts it, not each new read
	const lastRead = useRef(read);
	lastRead.current = read;
	const onConnected = (provider: string): void => {
		setAnnounce(connectedText(provider));
		focusBox.current = true;
		reread(true);
	};
	// step: the chip shows again (a connection removed): the status line empties, so the next connect is read even if it says the same
	useEffect(() => {
		if (readiness.kind === 'connect') setAnnounce('');
	}, [readiness.kind]);
	useEffect(() => {
		if (!ready) return;
		const boxOnView = !!boxRef.current && boxRef.current.getClientRects().length > 0;
		const handOff = readyHandOff(focusBox.current, chipShown.current, modelReadyText(lastRead.current, turnModel.current), boxOnView);
		focusBox.current = false;
		chipShown.current = false;
		if (handOff.announce) setAnnounce(handOff.announce);
		if (handOff.focus) focusBoxAfterConnect(boxRef.current, trayRef.current, sent.current);
	}, [ready]);

	// step: the mascot is the screen's face: large, and smaller in a narrow pane
	const rootRef = useRef<HTMLDivElement>(null);
	const width = useWidth(rootRef);
	const mascot = mascotSizeFor(width);
	const narrow = width > 0 && width < NARROW_PANE;

	/**
	 * A starting point fills the box and puts the cursor at its end; the person finishes the sentence and
	 * sends it. A prompt that waited for a model is dropped: the box no longer holds it.
	 */
	const fill = (prompt: string) => {
		if (kept.text !== null) {
			kept.drop();
			setWaiting(false);
		}
		setValue(prompt);
		requestAnimationFrame(() => {
			const el = boxRef.current;
			if (!el) return;
			el.focus();
			el.setSelectionRange(prompt.length, prompt.length);
		});
	};

	/** Opens a document from here: in place while the session is empty, else (or on request) in a new tab. */
	const go = (e: React.MouseEvent, uri: string, label: string) => {
		const docs = getDocs();
		if (docs) openFromStart(docs, sessionId, uri, label, opensBehind(e, sent.current, value));
	};
	const openWizard = (e: React.MouseEvent) => go(e, WIZARD_URI, 'Untitled');
	const openApp = (e: React.MouseEvent, app: StoredApp) => go(e, builderUri(app.id), app.name);

	// step: back from Settings (an overlay or another tab) the focus comes into this screen from outside it: read again
	const onFocusIn = (e: React.FocusEvent<HTMLDivElement>) => {
		if (!e.currentTarget.contains(e.relatedTarget as Node | null) && !settled.current && !connecting.current) reread(false);
	};

	return (
		<div ref={rootRef} style={styles.root} onFocus={onFocusIn}>
			<div style={styles.column}>
				<div style={styles.hero}>
					<p role="status" style={styles.announcer}>
						{readiness.kind === 'failed' ? CHECK_FAILED : announce}
					</p>
					<AgentMascot state={mascotState} size={mascot.size} zoom={mascot.zoom} />
					<h1 style={styles.title}>What do you want to build?</h1>
				</div>

				{readiness.kind === 'failed' && !disabled && (
					<div style={styles.notice}>
						<span style={styles.noticeText}>
							{CHECK_FAILED}
							{waiting ? ' Your prompt waits until they can be checked.' : ''}
						</span>
						<Button variant="ghost" small onClick={() => reread(true)}>
							Retry
						</Button>
					</div>
				)}
				{readiness.kind === 'reading' && waiting && !disabled && (
					<p role="status" style={styles.notice}>
						{CHECKING}
					</p>
				)}

				{/* step: marked until the screen settles (connected, models read), so a first tour counts the connect chip right */}
				<div data-rr-tour="builder-prompt" data-rr-tour-settling={disabled || readiness.kind === 'reading' || apps === null ? '' : undefined} style={boxStyle(focused)}>
					<textarea
						ref={boxRef}
						aria-label="Describe what you want to build"
						aria-describedby={hintId}
						style={styles.textarea}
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
					{readiness.kind === 'connect' && model && trayOpen && <ConnectTray ref={trayRef} id={trayId} setup={readiness.setup} keyFields={readiness.keyFields} preselect={readiness.provider} model={model} waiting={waiting} disabled={disabled} narrow={narrow} onConnected={onConnected} onBusy={onBusy} onClose={closeTray} />}
					<div style={styles.boxRow}>
						<span id={hintId} style={styles.hint}>
							{waiting && readiness.kind === 'connect' && !trayOpen ? KEPT_LINE : 'Enter to start · Shift+Enter for a new line'}
						</span>
						<span style={styles.boxEnd}>
							{readiness.kind === 'connect' && model ? <ConnectChip ref={chipRef} text={chipText(readiness.setup, connectBusy, readiness.provider)} open={trayOpen} trayId={trayId} busy={connectBusy} disabled={disabled} onToggle={toggleTray} /> : showsPicker(readiness) && model?.picker}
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
							<Button variant="ghost" small disabled={disabled} onClick={() => fill(text)}>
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
											<AppWindow size={16} aria-hidden />
										</span>
										<span style={{ display: 'block', minWidth: 0 }}>
											<span style={{ ...styles.cardTitle, ...styles.ellipsis, display: 'block' }}>{app.name}</span>
											{app.description && <span style={{ ...styles.cardText, ...styles.ellipsis, display: 'block' }}>{app.description}</span>}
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

/**
 * Rocket Builder's AgentHost.startScreen: shown while the workspace is in
 * Builder mode, read live from the same prefs key useRocketMode reads.
 *
 * @param appId - The hosting app's id (its prefs partition).
 */
export function builderStartScreen(appId: string): AgentStartScreen {
	const store = appPrefsStore(appId);
	return {
		shown: () => rocketModeOf(store.get(ROCKET_MODE_KEY)) === 'builder',
		subscribe: (onChange) => store.subscribe(onChange),
		View: BuilderStart,
	};
}
