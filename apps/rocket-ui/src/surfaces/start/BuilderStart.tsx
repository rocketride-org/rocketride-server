// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Builder mode's start screen: the empty view of an Agent conversation tab (AgentHost.startScreen). The box
 * sends the conversation's first message in place; a starting point fills the box; a card opens like a browser's
 * new tab page (openFromStart). Until the model the first turn will ask can answer, a connect chip and tray
 * (ConnectModelCard) take the picker's place, and a prompt sent meanwhile is kept (KeptPrompt) and goes out
 * once one is connected. Nothing pushes a connection change, so readiness is read again when the window, the
 * page or this screen gets the focus back. Coder mode keeps the stock welcome.
 */

import React, { useCallback, useEffect, useId, useReducer, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { AppWindow, Plus } from 'lucide-react';
import { Button, commonStyles, getClient } from 'shell';
import type { Documents, DocumentsState } from 'shell';
import { AgentSession } from 'shared/modules/agent/agent';
import type { AgentStartScreen, AgentStartViewProps } from 'shared/modules/agent/host';
import { useAgentSessionState } from 'shared/modules/agent/agentStatus';
import { readKeyFields } from 'shared/modules/agent/connectModel';
import { readModelSetup } from 'shared/modules/agent/modelEngine';
import { AgentMascot } from 'shared/tools/agent/AgentMascot';
import { getDocs } from '../../docs';
import { builderUri } from '../../agent/userView';
import { appPrefsStore } from '../devtools/devToolPins';
import { ROCKET_MODE_KEY, rocketModeOf } from '../mode/rocketMode';
import { scanApps, type StoredApp } from '../preview/session/appStore';
import { setStartSettled } from '../tour/tourStops';
import { ConnectChip, ConnectTray, KEPT_LINE, SR_ONLY, chipText, focusFirstIn, mayMoveFocus } from './ConnectModelCard';
import { KeptPrompt } from './keptPrompt';
import { ReadGate, askedReady, readinessOf, type SetupRead, type TurnModel } from './readiness';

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

/** A card that is a real <button>, so a click's modifier keys and the middle button can be read; a starter is drawn as a small ghost button. */
const cardButtonStyle = (hovered: boolean, starter?: boolean): CSSProperties => ({
	margin: 0,
	borderWidth: 1,
	borderStyle: 'solid',
	borderColor: hovered ? 'var(--rr-border-hover)' : 'var(--rr-border)',
	font: 'inherit',
	cursor: 'pointer',
	...(starter ? { display: 'inline-flex', alignItems: 'center', height: 26, padding: '0 11px', borderRadius: 6, background: 'transparent', color: 'var(--rr-text-primary)', fontSize: 11, fontWeight: 400, whiteSpace: 'nowrap' } : { display: 'block', width: '100%', padding: 16, borderRadius: 8, background: 'var(--rr-bg-paper)', color: 'inherit', textAlign: 'left' }),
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

/** The first editor that matches, the active group's first. */
function findEditor(state: DocumentsState, match: (uri: string, editorId: string) => boolean): Placed | null {
	const found = Object.values(state.groups).flatMap((group) => group.editorIds.flatMap((editorId, index) => (match(state.editors[editorId]?.documentUri ?? '', editorId) ? [{ groupId: group.id, editorId, index }] : [])));
	return found.find((p) => p.groupId === state.activeGroupId) ?? found[0] ?? null;
}

/** The New App wizard's document. */
const WIZARD_URI = 'tool:apps/newapp';

/**
 * Does the open document `docUri` show the target `uri`? An app also matches its by-folder tab
 * (`tool:apps/<id>/<folder>`); the wizard matches only itself, never the by-folder tab of an app named `newapp`.
 */
export function showsTarget(uri: string, docUri: string): boolean {
	if (docUri === uri) return true;
	return uri.startsWith('tool:apps/') && uri !== WIZARD_URI && docUri.startsWith(`${uri}/`);
}

/** Focuses the editor `editorId` wherever it now sits (a no-op when it is gone). */
function focusEditor(docs: Pick<Documents, 'getState' | 'setActiveEditor'>, editorId: string): void {
	const at = findEditor(docs.getState(), (_uri, id) => id === editorId);
	if (at) docs.setActiveEditor(at.groupId, at.index);
}

/**
 * Opens `uri` from the start tab of conversation `sessionId`. In place: focus the document's tab when it is
 * open, else open it in the start tab's group; then close the start tab and focus the document again (closing
 * can move the active index). `newTab`: an open document changes nothing; otherwise it opens behind and the
 * start tab keeps the focus.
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

/**
 * Whether the model the first turn will ask can answer, read on mount, on reconnect, after a connect, on Retry,
 * and when the window, the page or this screen gets the focus back. An event's read is skipped while one runs,
 * just after one, while a tray connect runs (`connecting`), and once ready with nothing kept (`settled`).
 */
function useModelRead(turnModel: React.MutableRefObject<TurnModel>, disabled: boolean, settled: React.MutableRefObject<boolean>, connecting: React.MutableRefObject<boolean>): { read: 'reading' | 'failed' | SetupRead; reread: (force: boolean) => void } {
	const [read, setRead] = useState<'reading' | 'failed' | SetupRead>('reading');
	const [gate] = useState(() => new ReadGate());
	const reread = useCallback(
		(force: boolean) => {
			if (disabled) return;
			const id = gate.begin(force);
			if (id === null) return;
			void (async () => {
				const setup = await readModelSetup(getClient);
				let next: 'failed' | SetupRead = 'failed';
				if (setup) {
					// step: the key fields matter only while the connect chip shows
					const c = getClient();
					next = { setup, keyFields: askedReady(setup, turnModel.current) ? undefined : c ? await readKeyFields(c, setup.providers) : null };
				}
				if (!gate.end(id)) return;
				// step: an event's read that failed keeps what the last good one showed (a wake from sleep with
				// the socket not yet back); an asked-for one says it failed
				setRead((prev) => (next === 'failed' && !force && typeof prev === 'object' ? prev : next));
			})();
		},
		[disabled, gate, turnModel]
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

const CHECK_FAILED = 'Could not check your models.';
const connected = (provider: string): string => `Connected to ${provider}.`;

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

	// through a ref, so reread keeps its identity as the picker changes
	const turnModel = useRef<TurnModel>(() => undefined);
	turnModel.current = (setup) => model.pick(setup.ready, setup.reachable);
	const settled = useRef(false);
	// a tray connect chooses its provider before the key is checked: only its own reread counts
	const connecting = useRef(false);
	const [connectBusy, setConnectBusy] = useState(false);
	const onBusy = useCallback((busy: boolean) => {
		connecting.current = busy;
		setConnectBusy(busy);
	}, []);
	const { read, reread } = useModelRead(turnModel, disabled, settled, connecting);
	const readiness = readinessOf(read, turnModel.current);
	const ready = readiness.kind === 'ready';
	const trayRef = useRef<HTMLElement>(null);
	const chipRef = useRef<HTMLButtonElement>(null);
	const trayId = useId();
	const focusTray = useRef(false);
	const onSendRef = useRef(onSend);
	onSendRef.current = onSend;
	// the thread can unmount this screen before the [draft, value] effect writes the cleared draft
	const draftRef = useRef(draft);
	draftRef.current = draft;
	// the box clears only once the send took the text: if it throws, the prompt stays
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
	// a start screen drawn again with a prompt still kept (a mode switch) opens the tray again
	const [trayOpen, setTrayOpen] = useState(() => kept.text !== null);

	// a block, not an arrow's value: the host's return must not become a React cleanup
	useEffect(() => {
		onWaiting(waiting);
	}, [onWaiting, waiting]);
	useEffect(() => () => onWaiting(false), [onWaiting]);
	settled.current = ready && kept.text === null;

	// the conversation's model changed (a pick, a typed name): read again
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
		setWaiting(true);
		openTray();
	};

	useEffect(() => {
		if (!focusTray.current || !trayOpen || !trayRef.current) return;
		focusTray.current = false;
		focusFirstIn(trayRef.current);
	});

	// the tray stays through a failed check, so a Retry finds it as it was
	useEffect(() => {
		if (ready) setTrayOpen(false);
	}, [ready]);

	useEffect(() => {
		if (!ready || disabled) return;
		if (kept.ready() !== null) setWaiting(false);
	}, [ready, disabled, kept]);

	useEffect(() => {
		kept.edited(value.trim());
		if (kept.text === null) setWaiting(false);
	}, [kept, value]);

	const [announce, setAnnounce] = useState('');
	const focusBox = useRef(false);
	// the chip showed since the model was last ready: a read of its own that makes it ready is announced too
	const chipShown = useRef(false);
	if (readiness.kind === 'connect') chipShown.current = true;
	const lastRead = useRef(read);
	lastRead.current = read;
	const onConnected = (provider: string): void => {
		setAnnounce(connected(provider));
		focusBox.current = true;
		reread(true);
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
			if (!boxRef.current || boxRef.current.getClientRects().length === 0) return;
		}
		if (!sent.current && boxRef.current && mayMoveFocus(trayRef.current)) boxRef.current.focus();
	}, [ready]);

	const rootRef = useRef<HTMLDivElement>(null);
	const width = useWidth(rootRef);
	const narrow = width > 0 && width < 420;

	// step: the first Builder tour waits until this screen is on view (a tab kept behind another has no width)
	// and has settled: connected, its models read (or failed) and its apps read
	const tourReady = width > 0 && !disabled && readiness.kind !== 'reading' && apps !== null;
	const [token] = useState(() => ({}));
	useEffect(() => {
		setStartSettled(token, tourReady);
		return () => setStartSettled(token, false);
	}, [token, tourReady]);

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

	// back from Settings the focus comes into this screen from outside it: read again
	const onFocusIn = (e: React.FocusEvent<HTMLDivElement>) => {
		if (!e.currentTarget.contains(e.relatedTarget as Node | null) && !settled.current && !connecting.current) reread(false);
	};

	return (
		<div ref={rootRef} style={styles.root} onFocus={onFocusIn}>
			<div style={styles.column}>
				<div style={styles.hero}>
					<p role="status" style={SR_ONLY}>
						{readiness.kind === 'failed' ? CHECK_FAILED : announce}
					</p>
					<AgentMascot state={mascotState} size={narrow ? 60 : 80} zoom={1.25} />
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
						Checking your models...
					</p>
				)}

				<div data-rr-tour="builder-prompt" style={boxStyle(focused)}>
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
					{readiness.kind === 'connect' && trayOpen && <ConnectTray ref={trayRef} id={trayId} setup={readiness.setup} keyFields={readiness.keyFields} preselect={readiness.provider} model={model} waiting={waiting} disabled={disabled} narrow={narrow} onConnected={onConnected} onBusy={onBusy} onClose={closeTray} />}
					<div style={styles.boxRow}>
						<span id={hintId} style={styles.hint}>
							{waiting && readiness.kind === 'connect' && !trayOpen ? KEPT_LINE : 'Enter to start · Shift+Enter for a new line'}
						</span>
						<span style={styles.boxEnd}>
							{readiness.kind === 'connect' ? <ConnectChip ref={chipRef} text={chipText(readiness.setup, connectBusy, readiness.provider)} open={trayOpen} trayId={trayId} busy={connectBusy} disabled={disabled} onToggle={toggleTray} /> : ready && model.picker}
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

/** Rocket Builder's AgentHost.startScreen: shown while the workspace is in Builder mode, read live from the prefs key useRocketMode reads. */
export function builderStartScreen(appId: string): AgentStartScreen {
	const store = appPrefsStore(appId);
	return {
		shown: () => rocketModeOf(store.get(ROCKET_MODE_KEY)) === 'builder',
		subscribe: (onChange) => store.subscribe(onChange),
		View: BuilderStart,
	};
}
