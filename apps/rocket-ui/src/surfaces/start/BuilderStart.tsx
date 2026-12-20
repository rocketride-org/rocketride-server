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
 * - an idea card fills the prompt box (it sends nothing by itself);
 * - "Blank app" opens the New App wizard (`tool:apps/newapp`) and an app under
 *   "Your apps" opens its App Builder (`tool:apps/<id>`), as the Apps list does.
 *   Like a browser's new tab page: a plain click replaces this start tab
 *   while the session is empty (no draft), or focuses the app's tab when it is
 *   already open; Cmd/Ctrl-click or a middle-click (or any click once the box
 *   holds a draft or the first message is sent) opens it in a new tab behind
 *   and keeps the start tab, and changes nothing when it is already open.
 *   While disconnected, the cards are disabled.
 *
 * Coder mode keeps the conversation's stock welcome: shown() reads the mode
 * live, so a mode switch swaps the empty state and closes nothing.
 */

import React, { useEffect, useId, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { AppWindow, FileText, LayoutDashboard, MessageSquareText, Plus } from 'lucide-react';
import { Button } from 'shell';
import type { Documents, DocumentsState } from 'shell';
import type { AgentStartScreen, AgentStartViewProps } from 'shared/modules/agent/host';
import { useAgentSessionState } from 'shared/modules/agent/agentStatus';
import { AgentMascot } from 'shared/tools/agent/AgentMascot';
import { getDocs } from '../../docs';
import { builderUri } from '../../agent/userView';
import { appPrefsStore } from '../devtools/devToolPins';
import { ROCKET_MODE_KEY, rocketModeOf } from '../mode/rocketMode';
import { scanApps, type StoredApp } from '../preview/session/appStore';

// =============================================================================
// IDEAS
// =============================================================================

/** The idea cards: each fills the prompt box with its prompt. */
const IDEAS: Array<{ title: string; text: string; prompt: string; Icon: typeof FileText }> = [
	{
		title: 'Ask my documents',
		text: 'Chat with your PDFs and get answers with sources.',
		prompt: 'Build an app where I can ask questions about the PDFs in my documents folder and get answers with the source page.',
		Icon: MessageSquareText,
	},
	{
		title: 'Summarize reports',
		text: 'Drop in a long file and get the key points back.',
		prompt: 'Build an app that summarizes every long report I drop in, in five bullet points.',
		Icon: FileText,
	},
	{
		title: 'Live dashboard',
		text: "Charts of what's running, updated as it happens.",
		prompt: 'Build a live dashboard that shows how my automations are doing, with charts that update as they run.',
		Icon: LayoutDashboard,
	},
];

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
	lede: {
		margin: 0,
		fontSize: 13,
		lineHeight: 1.5,
		color: 'var(--rr-text-secondary)',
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
	boxRow: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'space-between',
	},
	hint: {
		marginRight: 12,
		fontSize: 11,
		color: 'var(--rr-text-caption)',
	},
	label: {
		fontSize: 11,
		fontWeight: 600,
		letterSpacing: 0.4,
		textTransform: 'uppercase',
		color: 'var(--rr-text-secondary)',
		marginBottom: 8,
	},
	ideas: {
		display: 'grid',
		gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))',
		gap: 10,
	},
	apps: {
		display: 'grid',
		gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))',
		gap: 10,
	},
	cardBody: {
		display: 'grid',
		rowGap: 4,
		textAlign: 'left',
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
const CardButton: React.FC<{ label?: string; onPress: (e: React.MouseEvent) => void; disabled?: boolean; children: React.ReactNode }> = ({ label, onPress, disabled, children }) => {
	const [hovered, setHovered] = useState(false);
	const middleDown = useRef(false);
	return (
		<button
			type="button"
			aria-label={label}
			disabled={disabled}
			style={{ ...cardButtonStyle(hovered && !disabled), ...(disabled ? { cursor: 'default', opacity: 0.6 } : undefined) }}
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
// COMPONENT
// =============================================================================

/**
 * The start screen of one empty conversation.
 *
 * @param props - {@link AgentStartViewProps}.
 */
export const BuilderStart: React.FC<AgentStartViewProps> = ({ sessionId, disabled, draft, onSend }) => {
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

	const canSend = !disabled && value.trim().length > 0;
	const submit = () => {
		if (!canSend) return;
		const text = value.trim();
		// the box clears only once the send has taken the text: if it throws, the prompt stays
		onSend(text);
		sent.current = true;
		setValue('');
		draft?.set('');
	};

	/** An idea card fills the box and puts the cursor at its end; the person sends it. */
	const fill = (prompt: string) => {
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

	return (
		<div style={styles.root}>
			<div style={styles.column}>
				<div style={styles.hero}>
					<AgentMascot state={mascotState} size={48} />
					<h1 style={styles.title}>What do you want to build?</h1>
					<p style={styles.lede}>Describe it in plain words. The agent builds it and shows you a live preview as it goes.</p>
				</div>

				<div style={boxStyle(focused)}>
					<textarea
						ref={boxRef}
						aria-label="Describe what you want to build"
						aria-describedby={hintId}
						style={styles.textarea}
						value={value}
						disabled={disabled}
						placeholder={disabled ? 'Connecting...' : 'An app where my team can ask questions about our PDF contracts…'}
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
					<div style={styles.boxRow}>
						<span id={hintId} style={styles.hint}>
							Enter to start · Shift+Enter for a new line
						</span>
						<Button variant="primary" disabled={!canSend} onClick={submit}>
							Start building
						</Button>
					</div>
				</div>

				<div>
					<div style={styles.label}>Start from an idea</div>
					<div style={styles.ideas}>
						{IDEAS.map(({ title, text, prompt, Icon }) => (
							<CardButton key={title} disabled={disabled} onPress={() => fill(prompt)}>
								<span style={styles.cardBody}>
									<span style={styles.icon}>
										<Icon size={15} aria-hidden />
									</span>
									<span style={styles.cardTitle}>{title}</span>
									<span style={styles.cardText}>{text}</span>
								</span>
							</CardButton>
						))}
						<CardButton disabled={disabled} onPress={openWizard}>
							<span style={styles.cardBody}>
								<span style={styles.icon}>
									<Plus size={15} aria-hidden />
								</span>
								<span style={styles.cardTitle}>Blank app</span>
								<span style={styles.cardText}>Name it and start from an empty app yourself.</span>
							</span>
						</CardButton>
					</div>
				</div>

				{apps && apps.length > 0 && (
					<div>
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
