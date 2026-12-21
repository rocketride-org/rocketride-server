// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Connecting a model from the start screen's prompt box, while the model the first turn would ask cannot
 * answer. Two parts:
 * - The chip (ConnectChip) sits in the model picker's slot. It names the one press waiting in the tray
 *   ("Use your OpenAI"), else "Connect a model", and only opens and closes the tray.
 * - The tray (ConnectTray) opens inside the box. What the person already has comes first, one press
 *   each: a provider that is connected, their own connection not yet chosen for the agent, and the
 *   workspace's or the home team's (for an admin of it). A member is told to ask an admin. Below them,
 *   folded behind "Add a key instead" when there are any, is one row: a provider menu (every provider,
 *   the connected ones marked), the API key, and Connect. A provider a key alone cannot connect (a
 *   sign-in, a region, a server you run) is set up in Agent Connections. The link to Settings, to manage
 *   connections, is always there.
 */

import { forwardRef, useCallback, useEffect, useId, useRef, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { AlertCircle, ChevronDown } from 'lucide-react';
import { CONNECTIONS_LANDING_SECTION } from 'rocketride';
import { Button, InputField, getClient } from 'shell';
import { chooseConnection, connectProvider, providerMenu } from 'shared/modules/agent/connectModel';
import type { AgentStartModel } from 'shared/modules/agent/host';
import type { Provider, ProviderId } from 'shared/modules/agent/model';
import { levelOf, type ModelSetup, type SharedConnection } from 'shared/modules/agent/modelEngine';

// =============================================================================
// TEXT
// =============================================================================

/** The chip's text when no one press would do it, and the tray's name. */
export const CONNECT_TITLE = 'Connect a model';

/** The line shown while a prompt waits for a model. */
export const KEPT_LINE = 'Your prompt is kept. It starts once a model is connected.';

/** The link to the Connections page: it manages connections, it does not choose one for the agent. */
export const ADVANCED_LINK = 'Manage connections in Settings';

/** What a button says while its step runs. */
const CONNECTING = 'Connecting...';

/** "a" or "an" before a provider's name. */
export const articleOf = (title: string): string => (/^[aeiou]/i.test(title) ? 'an' : 'a');

/** The level a shared connection belongs to, as the tray names it. */
const levelName = (shared: Pick<SharedConnection, 'level'>): string => (shared.level === 'org' ? 'workspace' : 'team');

/**
 * What the tray says of a provider whose only connection is the workspace's or the home team's, which no
 * one chose for the agent: an admin of it may choose it here; anyone else asks one, or adds a key.
 */
export function sharedText(provider: Provider, shared: Pick<SharedConnection, 'level' | 'mayChoose'>): string {
	const level = levelName(shared);
	const has = `Your ${level} has ${articleOf(provider.title)} ${provider.title} connection`;
	if (shared.mayChoose) return `${has} the agent does not use yet.`;
	return `${has}, but no admin has chosen it for the agent. Ask a ${level} admin, or add your own key.`;
}

/** The button that chooses a shared connection for the agent. */
export function sharedButtonText(provider: Provider, shared: Pick<SharedConnection, 'level'>): string {
	return `Use ${levelName(shared)} ${provider.title}`;
}

/** Who a shared connection chosen for the agent applies to. */
export function sharedReachText(shared: Pick<SharedConnection, 'level'>): string {
	return shared.level === 'org' ? 'Everyone in the workspace without their own choice will use it.' : 'Everyone on your team without their own choice will use it.';
}

/** What the tray says of a provider that is connected and can answer now, when the conversation's model is another's. */
export function readyText(provider: Provider): string {
	return `${provider.title} is connected.`;
}

/** What the tray says of a provider the person has a connection of, not yet chosen for the agent. */
export function ownText(provider: Provider): string {
	return `You have ${articleOf(provider.title)} ${provider.title} connection the agent does not use yet.`;
}

/** What the tray says of a provider it cannot connect with a key alone. */
export function setupElsewhereText(provider: Provider): string {
	return provider.models.kind === 'typed' ? `${provider.title} connects to a server you run. Add its address and key in Agent Connections, then come back to enter its model name.` : `${provider.title} needs more than an API key, such as a region or a sign-in.`;
}

// =============================================================================
// WHAT THE PERSON ALREADY HAS
// =============================================================================

/** A provider one press away, or (`name`) connected and waiting for a typed model name. */
export interface QuickRow {
	provider: Provider;
	kind: 'ready' | 'name' | 'own' | 'shared';
	/** The press's text; none for `name`, which takes the model picker. */
	button?: string;
}

/** Every provider in menu order: the featured first, then the rest. */
const inMenuOrder = (providers: readonly Provider[]): Provider[] => {
	const { featured, more } = providerMenu(providers);
	return [...featured, ...more];
};

/**
 * What the person already has, one row per provider: connected first, then their own connection not yet
 * chosen, then the workspace's or team's that they may choose; the provider the first turn would ask
 * leads. A shared connection they may not choose is not a row (the tray says to ask an admin).
 *
 * @param setup - What the engine and the person's connections say.
 * @param preselect - The provider the first turn would ask, when it has one.
 */
export function quickRows(setup: ModelSetup, preselect?: ProviderId): QuickRow[] {
	const rank = { ready: 0, name: 0, own: 1, shared: 2 } as const;
	const rows: QuickRow[] = [];
	for (const provider of inMenuOrder(setup.providers)) {
		if (setup.ready.some((ready) => ready.id === provider.id)) {
			rows.push(provider.models.kind === 'typed' ? { provider, kind: 'name' } : { provider, kind: 'ready', button: `Use ${provider.title}` });
			continue;
		}
		if (setup.unchosen.has(provider.id)) {
			rows.push({ provider, kind: 'own', button: `Use your ${provider.title}` });
			continue;
		}
		const shared = setup.shared.get(provider.id);
		if (shared?.mayChoose) rows.push({ provider, kind: 'shared', button: sharedButtonText(provider, shared) });
	}
	const lead = (row: QuickRow): number => (row.provider.id === preselect ? -1 : rank[row.kind]);
	return rows
		.map((row, i) => ({ row, i }))
		.sort((a, b) => lead(a.row) - lead(b.row) || a.i - b.i)
		.map(({ row }) => row);
}

/**
 * The chip's text: the one press waiting in the tray (the first turn's provider's, else the first), else
 * "Connect a model"; "Connecting..." while a step runs.
 *
 * @param setup - What the engine and the person's connections say.
 * @param busy - A connect step runs.
 * @param preselect - The provider the first turn would ask.
 */
export function chipText(setup: ModelSetup, busy: boolean, preselect?: ProviderId): string {
	if (busy) return CONNECTING;
	return quickRows(setup, preselect).find((row) => row.button)?.button ?? CONNECT_TITLE;
}

/**
 * The provider the tray's key row starts on: the one the first turn would ask, else the first that is one
 * step away (connected, or a connection to use), else one the workspace or team has that a member asks an
 * admin about, else the first featured, else the first.
 */
export function firstOf(providers: readonly Provider[], setup: ModelSetup, preselect?: ProviderId): ProviderId {
	const all = inMenuOrder(providers);
	const near = (provider: Provider): boolean => setup.unchosen.has(provider.id) || !!setup.shared.get(provider.id)?.mayChoose || setup.ready.some((ready) => ready.id === provider.id);
	const asked = (provider: Provider): boolean => !!setup.shared.get(provider.id) && !setup.shared.get(provider.id)?.mayChoose;
	return (all.find((provider) => provider.id === preselect) ?? all.find(near) ?? all.find(asked) ?? all[0])?.id ?? '';
}

/** The provider the key row opens on when the person asks for it: the first without a one-press row, the one a member asks about first. */
function firstKeyOf(setup: ModelSetup, rows: readonly QuickRow[], preselect?: ProviderId): ProviderId {
	const all = inMenuOrder(setup.providers).filter((provider) => !rows.some((row) => row.provider.id === provider.id));
	const asked = (provider: Provider): boolean => !!setup.shared.get(provider.id);
	return (all.find((provider) => provider.id === preselect) ?? all.find(asked) ?? all[0] ?? setup.providers[0])?.id ?? '';
}

// =============================================================================
// FOCUS
// =============================================================================

/**
 * Whether a step that ended may move the focus: only while it is nowhere (on the body or the root, as when
 * the press that started the step disabled its button, or when what held it is gone) or still inside
 * `within`; never away from where the person went while the step ran, another frame or window included.
 *
 * @param within - The element the focus may be taken from (the tray); null when it is gone.
 * @param doc - The document; the page's own by default.
 * @returns True if the focus may be moved.
 */
export function mayMoveFocus(within: Element | null, doc: Document = document): boolean {
	if (typeof doc.hasFocus === 'function' && !doc.hasFocus()) return false;
	const active = doc.activeElement;
	return !active || active === doc.body || active === doc.documentElement || (!!within && within.contains(active));
}

/** The attribute that marks the control a tray that just opened focuses (on an input, or on a wrapper of a button). */
const FIRST = 'data-rr-tray-first';

/** Whether an element can take the focus as the tray's first control. */
const isControl = (el: Element): boolean => (el.tagName === 'INPUT' || el.tagName === 'BUTTON' || el.tagName === 'SELECT') && el.getAttribute('disabled') === null;

/** The first element under `node`, in document order, that passes `test`. A walk over childNodes, so it needs no selector engine. */
function findUnder(node: Node, test: (el: Element) => boolean): Element | null {
	for (const child of Array.from(node.childNodes)) {
		if (child.nodeType !== 1) continue;
		const el = child as Element;
		if (test(el)) return el;
		const deeper = findUnder(el, test);
		if (deeper) return deeper;
	}
	return null;
}

/**
 * The control a tray that just opened focuses: the first one-press button, else the key field, else the
 * tray itself.
 *
 * @param tray - The tray.
 */
export function trayFocusTarget(tray: HTMLElement): HTMLElement {
	const marked = findUnder(tray, (el) => el.getAttribute(FIRST) !== null);
	if (marked && isControl(marked)) return marked as HTMLElement;
	const inner = marked ? findUnder(marked, isControl) : null;
	return (inner as HTMLElement | null) ?? tray;
}

/** Focuses the tray's first control (see {@link trayFocusTarget}). */
export function focusFirstIn(tray: HTMLElement): void {
	trayFocusTarget(tray).focus();
}

/**
 * Opens the connect tray from its chip, or, when it is already open, focuses its first control. Pressing
 * the chip of an open tray would close it.
 *
 * @param chip - The connect chip.
 * @param doc - The document; the page's own by default.
 * @param press - Presses the chip; opening focuses the tray's first control once it is drawn.
 */
export function openConnect(chip: HTMLElement, doc: Document = document, press: (el: HTMLElement) => void = (el) => el.click()): void {
	const tray = chip.getAttribute('aria-expanded') === 'true' ? doc.getElementById(chip.getAttribute('aria-controls') ?? '') : null;
	if (tray) focusFirstIn(tray);
	else press(chip);
}

// =============================================================================
// STYLES
// =============================================================================

const styles: Record<string, CSSProperties> = {
	text: { margin: 0, fontSize: 12, lineHeight: 1.5, color: 'var(--rr-text-secondary)' },
	note: { margin: 0, fontSize: 12, fontWeight: 600, color: 'var(--rr-text-primary)' },
	// the text in the primary colour (the error colour is too faint on paper in some themes), marked by an
	// icon and a bar in the error colour
	error: { display: 'grid', gridTemplateColumns: 'auto minmax(0, 1fr)', columnGap: 6, alignItems: 'start', margin: 0, paddingLeft: 8, borderLeft: '2px solid var(--rr-color-error)', fontSize: 12, lineHeight: 1.5, color: 'var(--rr-text-primary)' },
	errorIcon: { display: 'flex', marginTop: 2, color: 'var(--rr-color-error)' },
	select: {
		height: 30,
		minWidth: 0,
		width: '100%',
		padding: '0 8px',
		borderRadius: 6,
		border: '1px solid var(--rr-border-input)',
		background: 'var(--rr-bg-input)',
		color: 'var(--rr-text-primary)',
		font: 'inherit',
		fontSize: 12,
	},
	// read by screen readers only
	hidden: { position: 'absolute', width: 1, height: 1, margin: -1, padding: 0, overflow: 'hidden', clip: 'rect(0 0 0 0)', whiteSpace: 'nowrap', border: 0 },
	foot: { display: 'flex', alignItems: 'center', justifyContent: 'flex-start' },
	stack: { display: 'grid', rowGap: 6, justifyItems: 'start' },
	chipIcon: { display: 'inline-flex', marginLeft: 6 },
};

/** The tray: a band inside the prompt box, above its bottom row. Its outline shows while it holds the focus itself. */
const trayStyle = (focused: boolean): CSSProperties => ({
	position: 'relative',
	display: 'grid',
	rowGap: 10,
	paddingTop: 10,
	borderTop: '1px solid var(--rr-border)',
	outline: focused ? '2px solid var(--rr-border-focus)' : 'none',
	outlineOffset: 2,
});

/** A one-press row: its text, and its button at the right; stacked in a narrow pane. */
const rowStyle = (narrow: boolean): CSSProperties => (narrow ? { display: 'grid', rowGap: 6, justifyItems: 'start' } : { display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) auto', columnGap: 12, alignItems: 'center' });

/** The key row: provider, key, Connect; one column in a narrow pane. */
const keyRowStyle = (narrow: boolean): CSSProperties => (narrow ? { display: 'grid', rowGap: 6 } : { display: 'grid', gridTemplateColumns: 'minmax(0, 11em) minmax(0, 1fr) auto', columnGap: 8, alignItems: 'center' });

/** A native control's focus ring, drawn while focused, as the prompt box draws its own. */
const ringed = (style: CSSProperties, focused: boolean): CSSProperties => ({ ...style, outline: focused ? '2px solid var(--rr-border-focus)' : 'none', outlineOffset: 1 });

/** The chip: the height of the button beside it, outlined in the brand colour so it reads as the one step left. */
const chipStyle = (focused: boolean, hovered: boolean, inactive: boolean): CSSProperties => ({
	display: 'inline-flex',
	alignItems: 'center',
	height: 34,
	maxWidth: '100%',
	padding: '0 12px',
	margin: 0,
	borderRadius: 7,
	border: '1px solid var(--rr-brand)',
	background: hovered && !inactive ? 'var(--rr-bg-list-hover)' : 'transparent',
	color: 'var(--rr-text-primary)',
	font: 'inherit',
	fontSize: 13,
	fontWeight: 600,
	whiteSpace: 'nowrap',
	overflow: 'hidden',
	textOverflow: 'ellipsis',
	cursor: inactive ? 'default' : 'pointer',
	opacity: inactive ? 0.6 : 1,
	outline: focused ? '2px solid var(--rr-border-focus)' : 'none',
	outlineOffset: 2,
});

// =============================================================================
// THE CHIP
// =============================================================================

export interface ConnectChipProps {
	/** What it says: see {@link chipText}. */
	text: string;
	/** The tray is open. */
	open: boolean;
	/** The tray's id, named while it is open. */
	trayId: string;
	/** A connect step runs: a press does nothing (the chip keeps the focus: it is not disabled). */
	busy: boolean;
	/** No server connection. */
	disabled: boolean;
	/** Opens or closes the tray. */
	onToggle: () => void;
}

/**
 * The connect chip, in the model picker's slot while no model can answer. It carries the tour's connect anchor.
 *
 * @param props - {@link ConnectChipProps}; the ref is the button, which takes the focus back when the tray closes.
 */
export const ConnectChip = forwardRef<HTMLButtonElement, ConnectChipProps>(({ text, open, trayId, busy, disabled, onToggle }, ref) => {
	const [focused, setFocused] = useState(false);
	const [hovered, setHovered] = useState(false);
	return (
		<button
			ref={ref}
			type="button"
			data-rr-tour="builder-connect"
			aria-expanded={open}
			aria-controls={open ? trayId : undefined}
			aria-disabled={busy || undefined}
			disabled={disabled}
			style={chipStyle(focused, hovered, disabled || busy)}
			onClick={() => {
				if (!busy) onToggle();
			}}
			onFocus={() => setFocused(true)}
			onBlur={() => setFocused(false)}
			onMouseEnter={() => setHovered(true)}
			onMouseLeave={() => setHovered(false)}
		>
			{text}
			<span style={{ ...styles.chipIcon, transform: open ? 'rotate(180deg)' : undefined }}>
				<ChevronDown size={13} aria-hidden />
			</span>
		</button>
	);
});
ConnectChip.displayName = 'ConnectChip';

// =============================================================================
// THE TRAY
// =============================================================================

export interface ConnectTrayProps {
	/** The tray's id, which the chip names in aria-controls. */
	id?: string;
	/** What the engine and the person's connections say, and each provider's key field. */
	setup: ModelSetup;
	/** The key field of each provider a key alone connects. */
	keyFields: ReadonlyMap<ProviderId, string>;
	/** The conversation's model. */
	model: AgentStartModel;
	/** A prompt waits for a model: the tray says so. */
	waiting: boolean;
	/** Nothing can be sent or connected (no server connection). */
	disabled: boolean;
	/** The provider to start on: the one the conversation's first turn would ask, when it has one. */
	preselect?: ProviderId;
	/** The pane is narrow: rows stack. */
	narrow?: boolean;
	/** A provider is ready (its title): read the setup again. */
	onConnected: (provider: string) => void;
	/** A connect starts (true) or has ended (false), even if the tray is gone by then: the provider may look ready before its key is checked. */
	onBusy?: (busy: boolean) => void;
	/** Escape: the tray asks to close (never while a step runs). */
	onClose?: () => void;
}

/**
 * The connect tray.
 *
 * @param props - {@link ConnectTrayProps}; the ref is the tray, which takes the focus after a failed one-press step.
 */
export const ConnectTray = forwardRef<HTMLElement, ConnectTrayProps>(({ id, setup, keyFields, model, waiting, disabled, preselect, narrow = false, onConnected, onBusy, onClose }, forwarded) => {
	const keyId = useId();
	const selectId = useId();
	const noteId = useId();
	const rows = quickRows(setup, preselect);
	const hasRow = (pid: ProviderId | undefined): boolean => !!pid && rows.some((row) => row.provider.id === pid);
	const [picked, setPicked] = useState<ProviderId>(() => firstOf(setup.providers, setup, preselect));
	const [keyShown, setKeyShown] = useState(() => rows.length === 0 || (!!preselect && setup.providers.some((p) => p.id === preselect) && !hasRow(preselect)));
	const [key, setKey] = useState('');
	const [busy, setBusy] = useState<ProviderId | 'key' | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [focus, setFocus] = useState<'tray' | 'select' | 'key' | null>(null);
	// step: after "Add a key instead", the key field (else the provider menu) takes the focus once drawn
	const focusKey = useRef(false);
	// step: the tray is the parent's ref, and this tray's own, to take the focus after a failed step
	const tray = useRef<HTMLElement | null>(null);
	const ref = useCallback(
		(el: HTMLElement | null) => {
			tray.current = el;
			if (typeof forwarded === 'function') forwarded(el);
			else if (forwarded) forwarded.current = el;
		},
		[forwarded]
	);
	const provider = setup.providers.find((p) => p.id === picked);
	const keyField = provider ? keyFields.get(provider.id) : undefined;
	const pickedIsReady = !!provider && setup.ready.some((ready) => ready.id === provider.id);
	const pickedUnchosen = !!provider && setup.unchosen.has(provider.id);
	const asked = inMenuOrder(setup.providers).flatMap((p) => {
		const shared = setup.shared.get(p.id);
		return shared && !shared.mayChoose && !setup.unchosen.has(p.id) ? [{ provider: p, shared }] : [];
	});

	const choose = (pid: ProviderId): void => {
		setPicked(pid);
		setKey('');
		setError(null);
	};

	// step: the model picker changed the conversation's provider: the key row follows it, and shows when
	// that provider has no one-press row
	const [followed, setFollowed] = useState(preselect);
	if (preselect !== followed) {
		setFollowed(preselect);
		if (preselect && setup.providers.some((p) => p.id === preselect)) {
			choose(preselect);
			if (!hasRow(preselect)) setKeyShown(true);
		}
	}

	useEffect(() => {
		if (!focusKey.current || !keyShown) return;
		focusKey.current = false;
		(document.getElementById(keyId) ?? document.getElementById(selectId))?.focus();
	});

	/**
	 * Runs one connect step; the tray stays, with what went wrong, until it succeeds.
	 *
	 * @param on - What runs it: a provider's one-press row, or the key row.
	 * @param step - The step.
	 */
	const run = async (on: ProviderId | 'key', step: (c: NonNullable<ReturnType<typeof getClient>>) => ReturnType<typeof connectProvider>, title: string): Promise<void> => {
		const c = getClient();
		if (!c || busy) return;
		setBusy(on);
		setError(null);
		onBusy?.(true);
		// connectProvider and chooseConnection never reject, so the end is always reported
		const result = await step(c);
		onBusy?.(false);
		setBusy(null);
		if (!result.ok) {
			setError(result.message);
			// step: the focus moves only if it is nowhere or still in the tray, never from where the person went
			// meanwhile. A failed key goes back to the key field to fix it (pressing Enter there kept it: the
			// field is read-only while busy, not disabled). A failed one-press row goes to the tray, unless the
			// focus is still on a control in it
			if (mayMoveFocus(tray.current)) {
				const field = on === 'key' ? document.getElementById(keyId) : null;
				if (field) field.focus();
				else if (tray.current && !tray.current.contains(document.activeElement)) tray.current.focus();
			}
			return;
		}
		setKey('');
		onConnected(title);
	};
	const connect = (): void => {
		if (provider && keyField && key.trim()) void run('key', (c) => connectProvider(c, provider, keyField, key, model.set), provider.title);
	};
	const take = (row: QuickRow): void => {
		const p = row.provider;
		if (row.kind === 'ready') {
			if (p.models.kind !== 'listed') return;
			model.set({ provider: p.id, model: p.models.default });
			onConnected(p.title);
			return;
		}
		if (row.kind === 'own') {
			const own = setup.unchosen.get(p.id);
			if (own) void run(p.id, (c) => chooseConnection(c, p, own.id, model.set), p.title);
			return;
		}
		const shared = setup.shared.get(p.id);
		if (row.kind === 'shared' && shared?.mayChoose) void run(p.id, (c) => chooseConnection(c, p, shared.connectionId, model.set, levelOf(shared)), p.title);
	};
	const toConnections = (): void => model.openSettings(CONNECTIONS_LANDING_SECTION);
	const showKey = (): void => {
		if (hasRow(picked)) choose(firstKeyOf(setup, rows, preselect));
		focusKey.current = true;
		setKeyShown(true);
	};

	const rowText = (row: QuickRow): ReactNode => {
		if (row.kind === 'own') return ownText(row.provider);
		if (row.kind === 'shared') {
			const shared = setup.shared.get(row.provider.id);
			return shared ? `${sharedText(row.provider, shared)} ${sharedReachText(shared)}` : null;
		}
		if (row.kind === 'name') return `${row.provider.title} is connected. Choose its model name:`;
		return readyText(row.provider);
	};

	const { featured, more } = providerMenu(setup.providers);
	const listed = more.filter((p) => p.models.kind !== 'typed');
	const typed = more.filter((p) => p.models.kind === 'typed');
	const option = (p: Provider): ReactNode => (
		<option key={p.id} value={p.id}>
			{setup.ready.some((r) => r.id === p.id) ? `${p.title} (connected)` : p.title}
		</option>
	);
	const firstRowWithButton = rows.findIndex((row) => row.button);

	return (
		<section
			ref={ref}
			id={id}
			tabIndex={-1}
			aria-label={CONNECT_TITLE}
			aria-describedby={waiting ? noteId : undefined}
			style={trayStyle(focus === 'tray')}
			onFocus={(e) => {
				if (e.target === e.currentTarget) setFocus('tray');
			}}
			onBlur={(e) => {
				if (e.target === e.currentTarget) setFocus(null);
			}}
			onKeyDown={(e) => {
				// step: Escape closes, never while a step runs (its answer would be lost), nor from the provider
				// menu (Escape there dismisses its list), nor from a popup drawn elsewhere (React passes its events up)
				if (e.key !== 'Escape' || busy || e.defaultPrevented || !onClose) return;
				const target = e.target as Element;
				if (target.tagName === 'SELECT' || !e.currentTarget.contains(target as Node)) return;
				e.preventDefault();
				e.stopPropagation();
				onClose();
			}}
		>
			{waiting && (
				<p id={noteId} role="status" style={styles.note}>
					{KEPT_LINE}
				</p>
			)}

			{setup.providers.length === 0 && <p style={styles.text}>This server offers no model providers.</p>}

			{rows.map((row, i) => (
				<div key={row.provider.id} style={rowStyle(narrow)}>
					<p style={styles.text}>{rowText(row)}</p>
					{row.button ? (
						<span {...(i === firstRowWithButton ? { [FIRST]: '' } : {})}>
							{/* step: later rows are ghost, not secondary: the brand colour is too faint as text on the box in some themes */}
							<Button variant={i === firstRowWithButton ? 'primary' : 'ghost'} wrap disabled={disabled || !!busy} onClick={() => take(row)}>
								{busy === row.provider.id ? CONNECTING : row.button}
							</Button>
						</span>
					) : (
						<span>{model.picker}</span>
					)}
				</div>
			))}

			{asked.map(({ provider: p, shared }) => (
				<p key={p.id} style={styles.text}>
					{sharedText(p, shared)}
				</p>
			))}

			{setup.providers.length > 0 && !keyShown && (
				<div>
					<Button variant="ghost" small disabled={disabled || !!busy} onClick={showKey}>
						Add a key instead
					</Button>
				</div>
			)}

			{setup.providers.length > 0 && keyShown && (
				<form
					style={{ display: 'grid', rowGap: 6 }}
					onSubmit={(e) => {
						e.preventDefault();
						connect();
					}}
				>
					<div style={keyRowStyle(narrow)}>
						<select
							id={selectId}
							aria-label="Provider"
							style={ringed(styles.select, focus === 'select')}
							value={picked}
							disabled={disabled || !!busy}
							onChange={(e) => {
								if (e.target.value) choose(e.target.value);
							}}
							onFocus={() => setFocus('select')}
							onBlur={() => setFocus(null)}
						>
							{featured.map(option)}
							{listed.length > 0 && <optgroup label="More providers">{listed.map(option)}</optgroup>}
							{typed.length > 0 && <optgroup label="Your own server">{typed.map(option)}</optgroup>}
						</select>
						{provider && !pickedIsReady && !pickedUnchosen && keyField && (
							<>
								<label htmlFor={keyId} style={styles.hidden}>
									{provider.title} API key
								</label>
								{/* step: never filled from, nor offered for saving as, a login: password managers ignore autocomplete off on a password field */}
								<InputField id={keyId} {...{ [FIRST]: '' }} name="provider-api-key" type="password" autoComplete="new-password" data-1p-ignore="" data-lpignore="true" data-form-type="other" spellCheck={false} placeholder={`Paste your ${provider.title} key`} value={key} disabled={disabled} readOnly={busy === 'key'} aria-busy={busy === 'key'} style={ringed({ width: '100%' }, focus === 'key')} onChange={(e) => setKey(e.target.value)} onFocus={() => setFocus('key')} onBlur={() => setFocus(null)} />
								<Button variant="primary" disabled={disabled || !!busy || !key.trim()} onClick={connect}>
									{busy === 'key' ? CONNECTING : 'Connect'}
								</Button>
							</>
						)}
					</div>
					{provider && !pickedIsReady && !pickedUnchosen && keyField && <p style={styles.text}>Your key is saved as a connection in Agent Connections.</p>}
					{provider && (pickedIsReady || pickedUnchosen) && <p style={styles.text}>{`You can use ${provider.title} with its button above.`}</p>}
					{provider && !pickedIsReady && !pickedUnchosen && !keyField && (
						<div style={styles.stack}>
							<p style={styles.text}>{setupElsewhereText(provider)}</p>
							<Button variant="ghost" disabled={disabled} onClick={toConnections}>
								Set up in Agent Connections
							</Button>
						</div>
					)}
				</form>
			)}

			{error && (
				<p role="alert" style={styles.error}>
					<span style={styles.errorIcon}>
						<AlertCircle size={13} aria-hidden />
					</span>
					<span>{error}</span>
				</p>
			)}
			<div style={styles.foot}>
				<Button variant="ghost" small disabled={disabled} onClick={toConnections}>
					{ADVANCED_LINK}
				</Button>
			</div>
		</section>
	);
});
ConnectTray.displayName = 'ConnectTray';
