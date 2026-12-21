// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Connecting a model from the start screen's prompt box while the turn's model cannot answer. The chip
 * (ConnectChip) sits in the model picker's slot and opens the tray (ConnectTray): what the person already
 * has, one press each, then, behind "Add a key instead", a provider menu, the API key and Connect. A provider
 * a key alone cannot connect is set up in Agent Connections.
 */

import { forwardRef, useEffect, useId, useImperativeHandle, useRef, useState } from 'react';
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

const CONNECTING = 'Connecting...';

const articleOf = (title: string): string => (/^[aeiou]/i.test(title) ? 'an' : 'a');

const levelName = (shared: Pick<SharedConnection, 'level'>): string => (shared.level === 'org' ? 'workspace' : 'team');

/** A provider whose only connection is the workspace's or home team's, not chosen for the agent: an admin may choose it; anyone else asks one. */
function sharedText(provider: Provider, shared: Pick<SharedConnection, 'level' | 'mayChoose'>): string {
	const level = levelName(shared);
	const has = `Your ${level} has ${articleOf(provider.title)} ${provider.title} connection`;
	if (shared.mayChoose) return `${has} the agent does not use yet.`;
	return `${has}, but no admin has chosen it for the agent. Ask a ${level} admin, or add your own key.`;
}

/** What the tray says of a provider it cannot connect with a key alone. */
function setupElsewhereText(provider: Provider): string {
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
 * What the person already has, one row per provider: connected, then their own connection not yet chosen,
 * then a shared one they may choose; the provider the first turn would ask (`preselect`) leads.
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
		if (shared?.mayChoose) rows.push({ provider, kind: 'shared', button: `Use ${levelName(shared)} ${provider.title}` });
	}
	const lead = (row: QuickRow): number => (row.provider.id === preselect ? -1 : rank[row.kind]);
	return rows
		.map((row, i) => ({ row, i }))
		.sort((a, b) => lead(a.row) - lead(b.row) || a.i - b.i)
		.map(({ row }) => row);
}

/** The chip's text: the one press waiting in the tray, else "Connect a model"; "Connecting..." while a step runs. */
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
 * Whether a step that ended may move the focus: only while it is nowhere (the body or the root) or still inside
 * `within` (null: gone); never from where the person went meanwhile, another frame or window included.
 */
export function mayMoveFocus(within: Element | null): boolean {
	if (!document.hasFocus()) return false;
	const active = document.activeElement;
	return !active || active === document.body || active === document.documentElement || (!!within && within.contains(active));
}

/** Marks what a tray that just opened focuses: an input, or a wrapper of a button. */
const FIRST = 'data-rr-tray-first';

const CONTROL = 'input:not([disabled]), button:not([disabled]), select:not([disabled])';

/** Focuses the tray's first control: the first one-press button, else the key field, else the tray itself. */
export function focusFirstIn(tray: HTMLElement): void {
	const marked = tray.querySelector(`[${FIRST}]`);
	const target = marked?.matches(CONTROL) ? marked : marked?.querySelector(CONTROL);
	((target as HTMLElement | null | undefined) ?? tray).focus();
}

/** The tour's way in: presses the chip, or, when the tray is open (a press would close it), focuses its first control. */
export function openConnect(chip: HTMLElement): void {
	const tray = chip.getAttribute('aria-expanded') === 'true' ? document.getElementById(chip.getAttribute('aria-controls') ?? '') : null;
	if (tray) focusFirstIn(tray);
	else chip.click();
}

// =============================================================================
// STYLES
// =============================================================================

/** Read by screen readers only. Local, not the shell's commonStyles.srOnly, which hosts before contract v15 lack. */
export const SR_ONLY: CSSProperties = { position: 'absolute', width: 1, height: 1, margin: -1, padding: 0, overflow: 'hidden', clip: 'rect(0 0 0 0)', whiteSpace: 'nowrap', border: 0 };

const styles: Record<string, CSSProperties> = {
	text: { margin: 0, fontSize: 12, lineHeight: 1.5, color: 'var(--rr-text-secondary)' },
	note: { margin: 0, fontSize: 12, fontWeight: 600, color: 'var(--rr-text-primary)' },
	// the text in the primary colour (the error colour is too faint on paper in some themes), marked by an
	// icon and a bar in the error colour
	error: { display: 'grid', gridTemplateColumns: 'auto minmax(0, 1fr)', columnGap: 6, alignItems: 'start', margin: 0, paddingLeft: 8, borderLeft: '2px solid var(--rr-color-error)', fontSize: 12, lineHeight: 1.5, color: 'var(--rr-text-primary)' },
	errorIcon: { display: 'flex', marginTop: 2, color: 'var(--rr-color-error)' },
	select: { height: 30, minWidth: 0, width: '100%', padding: '0 8px', borderRadius: 6, border: '1px solid var(--rr-border-input)', background: 'var(--rr-bg-input)', color: 'var(--rr-text-primary)', font: 'inherit', fontSize: 12 },
	foot: { display: 'flex', alignItems: 'center', justifyContent: 'flex-start' },
	chipIcon: { display: 'inline-flex', marginLeft: 6 },
};

/** The tray: a band inside the prompt box, above its bottom row. Its outline shows while it holds the focus itself. */
const trayStyle = (focused: boolean): CSSProperties => ({ position: 'relative', display: 'grid', rowGap: 10, paddingTop: 10, borderTop: '1px solid var(--rr-border)', outline: focused ? '2px solid var(--rr-border-focus)' : 'none', outlineOffset: 2 });

/** A one-press row: its text, and its button at the right; stacked in a narrow pane. */
const rowStyle = (narrow: boolean): CSSProperties => (narrow ? { display: 'grid', rowGap: 6, justifyItems: 'start' } : { display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) auto', columnGap: 12, alignItems: 'center' });

/** The key row: provider, key, Connect; one column in a narrow pane. */
const keyRowStyle = (narrow: boolean): CSSProperties => (narrow ? { display: 'grid', rowGap: 6 } : { display: 'grid', gridTemplateColumns: 'minmax(0, 11em) minmax(0, 1fr) auto', columnGap: 8, alignItems: 'center' });

/** A native control's focus ring, drawn while focused, as the prompt box draws its own. */
const ringed = (style: CSSProperties, focused: boolean): CSSProperties => ({ ...style, outline: focused ? '2px solid var(--rr-border-focus)' : 'none', outlineOffset: 1 });

/** The chip: the height of the button beside it, outlined in the brand colour so it reads as the one step left. */
const chipStyle = (focused: boolean, hovered: boolean, inactive: boolean): CSSProperties => ({ display: 'inline-flex', alignItems: 'center', height: 34, maxWidth: '100%', padding: '0 12px', margin: 0, borderRadius: 7, border: '1px solid var(--rr-brand)', background: hovered && !inactive ? 'var(--rr-bg-list-hover)' : 'transparent', color: 'var(--rr-text-primary)', font: 'inherit', fontSize: 13, fontWeight: 600, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', cursor: inactive ? 'default' : 'pointer', opacity: inactive ? 0.6 : 1, outline: focused ? '2px solid var(--rr-border-focus)' : 'none', outlineOffset: 2 });

// =============================================================================
// THE CHIP
// =============================================================================

export interface ConnectChipProps {
	text: string;
	open: boolean;
	trayId: string;
	/** A connect step runs: a press does nothing (the chip keeps the focus: it is not disabled). */
	busy: boolean;
	disabled: boolean;
	onToggle: () => void;
}

/** The connect chip, in the model picker's slot; it carries the tour's connect anchor, and takes the focus back when the tray closes. */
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
	id?: string;
	setup: ModelSetup;
	/** The key field of each provider a key alone connects. */
	keyFields: ReadonlyMap<ProviderId, string>;
	model: AgentStartModel;
	/** A prompt waits for a model: the tray says so. */
	waiting: boolean;
	disabled: boolean;
	/** The provider the first turn would ask, when it has one. */
	preselect?: ProviderId;
	narrow?: boolean;
	/** A provider is ready (its title): read the setup again. */
	onConnected: (provider: string) => void;
	/** A connect starts (true) or has ended (false), even if the tray is gone by then: the provider may look ready before its key is checked. */
	onBusy?: (busy: boolean) => void;
	/** Escape: the tray asks to close (never while a step runs). */
	onClose?: () => void;
}

/** The connect tray; its ref takes the focus after a failed one-press step. */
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
	const tray = useRef<HTMLElement>(null);
	useImperativeHandle(forwarded, () => tray.current as HTMLElement, []);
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

	/** Runs one connect step for a one-press row or the key row; the tray stays, with what went wrong, until it succeeds. */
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
		const p = row.provider;
		if (row.kind === 'own') return `You have ${articleOf(p.title)} ${p.title} connection the agent does not use yet.`;
		if (row.kind === 'shared') {
			const shared = setup.shared.get(p.id);
			return shared ? `${sharedText(p, shared)} Everyone ${shared.level === 'org' ? 'in the workspace' : 'on your team'} without their own choice will use it.` : null;
		}
		if (row.kind === 'name') return `${p.title} is connected. Choose its model name:`;
		return `${p.title} is connected.`;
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
			ref={tray}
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
								<label htmlFor={keyId} style={SR_ONLY}>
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
						<div style={rowStyle(true)}>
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
