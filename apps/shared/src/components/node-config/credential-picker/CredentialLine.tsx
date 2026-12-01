// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * CredentialLine — the node's one auth surface in its config (mockup M-3.9):
 *
 *   satisfied      the picked credential's name, origin and owner; a
 *                  Change… dropdown only once a second credential exists;
 *   missing        none usable: Add credential…; exactly one: it is picked
 *                  for the person; more: Choose…;
 *   scope upgrade  a notice naming the scopes the node now asks for, with
 *                  Allow (pick the same credential again, approving them).
 *
 * The dropdown is the shell's AnchoredPopup, grouped Yours / Team <name> /
 * Org <name> with "+ Add credential…" last; Add opens AddCredentialDialog,
 * and the new credential is picked on Save. A pick is the person's, stored
 * by the keyring per (pipeline project id, node): it never touches the node's config,
 * so it needs no Save of the panel. Everything goes through the
 * CredentialsApi seam; a host without one gets a plain note.
 */

import { CSSProperties, KeyboardEvent, ReactElement, RefObject, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Check } from 'lucide-react';
import { AnchoredPopup, Banner, Button, PopupRow, StatusDot, commonStyles, useLatest } from 'shell';

import { fieldStyles } from '../widgets/PropertyField';
import type { CredentialSummary, CredentialsApi, NodeCredentialState } from './api';
import AddCredentialDialog from './AddCredentialDialog';
import { useCredentialsHost } from './CredentialsContext';
import type { ICredentialsHost } from './CredentialsContext';
import { autoPickCandidate, credentialFieldSchema, credentialLineView, credentialTypeLabel, errorMessage, groupCredentials, scopeLabel } from './model';
import type { ICredentialsDecl } from './model';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The line's block, spaced like a field.
	block: {
		marginBottom: 14,
	} as CSSProperties,

	// The field label above the line.
	label: {
		...fieldStyles.label,
		marginBottom: 5,
	} as CSSProperties,

	// A note or a satisfied line: text on the panel, no box.
	status: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		minHeight: 26,
		fontSize: 13,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	muted: {
		...commonStyles.textMuted,
		...commonStyles.textEllipsis,
		flex: 1,
		minWidth: 0,
	} as CSSProperties,

	note: {
		...commonStyles.textMuted,
	} as CSSProperties,

	// Text and actions inside a banner: text left, actions right.
	bannerRow: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
	} as CSSProperties,

	bannerText: {
		flex: 1,
		minWidth: 0,
	} as CSSProperties,

	// The dropdown trigger's wrapper: the popup's anchor (the shell Button forwards no ref).
	anchor: {
		display: 'inline-flex',
		flexShrink: 0,
	} as CSSProperties,

	// Space above an action's error.
	errorGap: {
		marginTop: 8,
	} as CSSProperties,

	// --- The dropdown --------------------------------------------------------
	popup: {
		...commonStyles.popupMenu,
		padding: 6,
		minWidth: 260,
		maxWidth: 380,
	} as CSSProperties,

	groupLabel: {
		...commonStyles.labelUppercase,
		padding: '6px 10px 2px',
	} as CSSProperties,

	// A focusable item wrapper: the focus ring is its only affordance.
	item: {
		borderRadius: 4,
		outlineOffset: -2,
	} as CSSProperties,

	inert: {
		opacity: 0.45,
		pointerEvents: 'none',
	} as CSSProperties,

	check: {
		display: 'inline-flex',
		width: 14,
		flexShrink: 0,
		color: 'var(--rr-color-success)',
	} as CSSProperties,

	itemName: {
		...commonStyles.textEllipsis,
		minWidth: 0,
	} as CSSProperties,

	itemMeta: {
		...commonStyles.textMuted,
		...commonStyles.textEllipsis,
		marginLeft: 'auto',
		paddingLeft: 12,
		minWidth: 0,
	} as CSSProperties,

	divider: {
		...commonStyles.divider,
		margin: '4px 0',
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link CredentialLine}. */
export interface ICredentialLineProps {
	/** The node's credentials block. */
	decl: ICredentialsDecl;
	/** The node's component id in the `.pipe`; without one there is nothing to pick for. */
	nodeId?: string;
	/** Disables every action (the panel is saving, or the canvas is locked). */
	disabled?: boolean;
}

/** What the server said for one line, as last loaded. */
export interface ILineSnapshot {
	/** The node's credential state for this person. */
	state: NodeCredentialState;
	/** The credentials this person may pick. */
	usable: CredentialSummary[];
}

/** Props for the line's state holder: the line's own props and the host it reads. */
interface ILineStateProps extends ICredentialLineProps {
	/** The keyring and pipeline, or null where the host provides none. */
	host: ICredentialsHost | null;
}

/** Props for {@link CredentialLineView}: what the line draws, and what each action does. */
export interface ICredentialLineViewProps {
	/** The credential type's display word. */
	typeLabel: string;
	/** The id of the line's label element. */
	labelId: string;
	/** What was loaded, or null before the first load answers. */
	snapshot: ILineSnapshot | null;
	/** Why the latest load failed, if it did. */
	loadError: string | null;
	/** Why the latest pick failed, if it did. */
	actionError: string | null;
	/** No action, Retry included, may start: the panel is saving, the canvas is locked, or a pick or load is in flight. */
	inert: boolean;
	/** Whether the person opened the dropdown. */
	menuOpen: boolean;
	/** The dropdown trigger's wrapper, which the popup anchors to. */
	anchorRef: RefObject<HTMLSpanElement>;
	/** Loads the line again. */
	onRetry: () => void;
	/** Opens or closes the dropdown. */
	onToggleMenu: () => void;
	/** Closes the dropdown. */
	onCloseMenu: () => void;
	/** Picks a credential. */
	onChoose: (credentialId: string) => void;
	/** Opens the Add credential dialog. */
	onAdd: () => void;
}

/** What a load may do on the line's behalf. */
export interface ILoadGuard {
	/** The credential the automatic pick was already tried with, so it is tried once. */
	tried: { current: string | null };
	/** The automatic pick still in flight, which a later load waits for before it reads the state. */
	pending: { current: Promise<unknown> | null };
	/** Whether this load is still the line's latest. */
	isCurrent: () => boolean;
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The status dot of a picked credential: an OAuth credential that needs a
 * new sign-in, or a disabled one, is not quietly green.
 *
 * @param credential - The picked credential, when listed.
 * @returns The dot's variant.
 */
function dotOf(credential: CredentialSummary | undefined): 'success' | 'warning' | 'error' {
	if (credential?.status === 'auth_required') return 'warning';
	if (credential?.status === 'disabled') return 'error';
	return 'success';
}

/**
 * The words after a picked credential's name: its origin, its owner, and
 * any condition that stops it from working.
 *
 * @param credential - The picked credential.
 * @returns The muted text.
 */
function detailOf(credential: CredentialSummary): string {
	const condition = credential.status === 'auth_required' ? 'needs a new sign-in' : credential.status === 'disabled' ? 'disabled' : '';
	return [credential.origin, scopeLabel(credential), condition].filter(Boolean).join(' · ');
}

/** A number per keyring seam, so a line's identity can name the keyring it reads. */
const apiIds = new WeakMap<CredentialsApi, number>();
let nextApiId = 1;

/**
 * The identity of one credential line: its keyring, pipeline, node and
 * credential type. The line is keyed by it, so a change of any of them
 * starts a fresh line instead of showing the previous one's credential.
 *
 * @param host - The keyring and pipeline, or null.
 * @param nodeId - The node's component id.
 * @param type - The credential type.
 * @returns The key.
 */
export function credentialLineKey(host: ICredentialsHost | null, nodeId: string | undefined, type: string): string {
	// No keyring or no node: one identity, the plain note
	if (!host || !nodeId) return `none\u0000${type}`;
	// The seam object itself has no name; give each one a number the first time it is seen
	let apiId = apiIds.get(host.api);
	if (apiId === undefined) {
		apiId = nextApiId++;
		apiIds.set(host.api, apiId);
	}
	return [apiId, host.projectId, nodeId, type].join('\u0000');
}

/**
 * Loads one line: the node's state and the usable credentials, picking the
 * only usable credential when nothing is picked. A load that is no longer the
 * line's latest stops before it picks anything and returns nothing, so an
 * older load never sends a pick after a newer one has shown its answer. A
 * load that starts while an automatic pick is in flight waits for it, so it
 * never shows "nothing picked" for a pick the server is about to record.
 *
 * @param host - The keyring and pipeline.
 * @param nodeId - The node's component id.
 * @param type - The credential type.
 * @param guard - {@link ILoadGuard}.
 * @returns The snapshot to show, or null when the load was superseded.
 */
export async function loadCredentialLine(host: ICredentialsHost, nodeId: string, type: string, guard: ILoadGuard): Promise<ILineSnapshot | null> {
	// Step 1: an automatic pick another load sent is waited for (its failure is that load's to report)
	if (guard.pending.current) await guard.pending.current.catch(() => undefined);

	// Step 2: the server's state for this person and node (of the type the node declares), and what they may pick
	const [first, usable] = await Promise.all([host.api.state(host.projectId, nodeId, type), host.api.usable(type)]);
	if (!guard.isCurrent()) return null;
	let state = first;

	// Step 3: exactly one usable credential and nothing picked: it is picked, once, and
	// the server is asked again, since the pick is what it records
	const single = autoPickCandidate(state, usable);
	if (single && guard.tried.current !== single.id) {
		guard.tried.current = single.id;
		const sent = host.api.pick(host.projectId, nodeId, single.id);
		guard.pending.current = sent;
		try {
			await sent;
		} finally {
			// Only this load's own pick is cleared: a later one may have replaced it
			if (guard.pending.current === sent) guard.pending.current = null;
		}
		state = await host.api.state(host.projectId, nodeId, type);
	}

	// Step 4: the answer, unless a newer load started meanwhile
	return guard.isCurrent() ? { state, usable } : null;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the node's credential line. One line is one (keyring, pipeline,
 * node, type): when any of them changes the line starts afresh, so nothing of
 * the previous one stays on show or can be acted on while the new one loads.
 *
 * @param props - {@link ICredentialLineProps}.
 * @returns The line.
 */
export default function CredentialLine(props: ICredentialLineProps): ReactElement {
	const host = useCredentialsHost();
	return <LineState key={credentialLineKey(host, props.nodeId, props.decl.type)} host={host} {...props} />;
}

/**
 * Holds one line's state: what was loaded, the errors, the dropdown and the
 * Add dialog; the drawing is {@link CredentialLineView}'s.
 *
 * @param props - {@link ILineStateProps}.
 * @returns The line.
 */
function LineState({ host, decl, nodeId, disabled = false }: ILineStateProps): ReactElement {
	const typeLabel = credentialTypeLabel(decl.type);
	const labelId = `rr-credential-${nodeId ?? 'node'}-label`;
	const anchorRef = useRef<HTMLSpanElement>(null);

	const [loaded, setLoaded] = useState<ILineSnapshot | null>(null);
	const [loadError, setLoadError] = useState<string | null>(null);
	const [actionError, setActionError] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const [loading, setLoading] = useState(false);
	const [menuOpen, setMenuOpen] = useState(false);
	const [adding, setAdding] = useState(false);
	// The disabled state as it is now, for a pick that resolves after the render that started it
	const disabledNow = useLatest(disabled);

	// The latest load wins: an older one (a Retry pressed twice, an unmount) neither picks nor shows
	const generation = useRef(0);
	// The automatic pick is tried once per credential, so a server that still
	// reports nothing picked shows Choose… rather than picking in a loop
	const autoPicked = useRef<string | null>(null);
	// The automatic pick in flight, which a later load waits for
	const pendingPick = useRef<Promise<unknown> | null>(null);

	/** Loads the node's state and the usable credentials, picking the only one when nothing is picked. */
	const load = useCallback(async (): Promise<void> => {
		if (!host || !nodeId) return;
		const ticket = ++generation.current;
		const isCurrent = (): boolean => ticket === generation.current;
		// While a load runs the line is inert: no Retry, pick or Add starts beside it
		setLoading(true);
		try {
			// A superseded load comes back empty: it neither picked nor shows anything
			const snapshot = await loadCredentialLine(host, nodeId, decl.type, { tried: autoPicked, pending: pendingPick, isCurrent });
			if (!snapshot) return;
			setLoaded(snapshot);
			setLoadError(null);
		} catch (caught) {
			if (isCurrent()) setLoadError(errorMessage(caught));
		} finally {
			// The latest load ends the inert spell; a superseded one leaves it to the newer
			if (isCurrent()) setLoading(false);
		}
	}, [host, nodeId, decl.type]);

	// Load on mount (another keyring, pipeline, node or type is another line, keyed above);
	// the cleanup makes the running load stale
	useEffect(() => {
		void load();
		return () => {
			generation.current += 1;
		};
	}, [load]);

	/**
	 * Picks a credential for this person and node, then reloads the line.
	 *
	 * @param credentialId - The credential to pick.
	 */
	const choose = useCallback(
		async (credentialId: string): Promise<void> => {
			// A disabled line picks nothing, even for a credential its Add dialog just saved
			if (!host || !nodeId || disabledNow.current) return;
			setMenuOpen(false);
			setBusy(true);
			setActionError(null);
			// A refused pick leaves the line as it was and says why
			try {
				await host.api.pick(host.projectId, nodeId, credentialId);
				await load();
			} catch (caught) {
				setActionError(errorMessage(caught));
			} finally {
				setBusy(false);
			}
		},
		[host, nodeId, load, disabledNow]
	);

	/** Opens the Add dialog from the dropdown. */
	const openAdd = useCallback((): void => {
		setMenuOpen(false);
		setAdding(true);
	}, []);

	// --- A host with no keyring, or no node to pick for ------------------------
	if (!host || !nodeId) {
		return (
			<div style={styles.block}>
				<div style={styles.label}>Credential</div>
				<div style={styles.note}>Uses a {typeLabel} credential. Choosing one is not available here.</div>
			</div>
		);
	}

	// --- The line, and the Add dialog over it ------------------------------------
	// Nothing starts while the line is disabled, a pick is in flight, or a load is
	const inert = disabled || busy || loading;
	return (
		<>
			<CredentialLineView
				typeLabel={typeLabel}
				labelId={labelId}
				snapshot={loaded}
				loadError={loadError}
				actionError={actionError}
				inert={inert}
				menuOpen={menuOpen}
				anchorRef={anchorRef}
				onRetry={() => {
					// An inert line does not reload: a reload may pick the only credential
					if (!inert) void load();
				}}
				onToggleMenu={() => setMenuOpen((open) => !open)}
				onCloseMenu={() => setMenuOpen(false)}
				onChoose={(credentialId) => {
					// A line disabled while its dropdown was open picks nothing
					if (!inert) void choose(credentialId);
				}}
				onAdd={openAdd}
			/>
			{adding && <AddCredentialDialog type={decl.type} fields={credentialFieldSchema(decl)} disabled={disabled} onCreated={(credential) => choose(credential.id)} onClose={() => setAdding(false)} />}
		</>
	);
}

/**
 * Draws the line from what was loaded: the first load's progress or failure,
 * then the line by its view with the dropdown. A later load that fails keeps
 * the last answer on show with the error and Retry under it; an inert line
 * keeps its dropdown closed and its Retry disabled.
 *
 * @param props - {@link ICredentialLineViewProps}.
 * @returns The line.
 */
export function CredentialLineView({ typeLabel, labelId, snapshot, loadError, actionError, inert, menuOpen, anchorRef, onRetry, onToggleMenu, onCloseMenu, onChoose, onAdd }: ICredentialLineViewProps): ReactElement {
	// --- Not loaded yet, or the first load failed --------------------------------
	if (!snapshot) {
		return (
			<div style={styles.block}>
				<div style={styles.label}>Credential</div>
				{loadError ? (
					<Banner variant="error">
						<div style={styles.bannerRow}>
							<span style={styles.bannerText}>Could not read your {typeLabel} credentials: {loadError}</span>
							<Button variant="secondary" small disabled={inert} onClick={onRetry}>
								Retry
							</Button>
						</div>
					</Banner>
				) : (
					<div style={styles.note}>Checking the {typeLabel} credential…</div>
				)}
			</div>
		);
	}

	const view = credentialLineView(snapshot.state, snapshot.usable);
	const pickId = snapshot.state.pickId;

	/**
	 * The dropdown trigger, wrapped so the popup has an element to anchor to.
	 *
	 * @param label - The button's words.
	 * @param variant - Secondary inside a notice, ghost beside a satisfied line.
	 * @returns The trigger.
	 */
	const trigger = (label: string, variant: 'secondary' | 'ghost'): ReactElement => (
		<span ref={anchorRef} style={styles.anchor}>
			<Button variant={variant} small disabled={inert} ariaExpanded={menuOpen && !inert} onClick={onToggleMenu}>
				{label}
			</Button>
		</span>
	);

	// --- The line, by view ------------------------------------------------------
	let line: ReactElement;
	switch (view.kind) {
		case 'satisfied':
			line = (
				<div style={styles.status}>
					<StatusDot variant={dotOf(view.credential)} />
					<span>{view.credential ? <>Uses <b>{view.credential.name}</b></> : <>Uses a {typeLabel} credential</>}</span>
					<span style={styles.muted}>{view.credential ? detailOf(view.credential) : ''}</span>
					{view.canChoose && trigger('Change…', 'ghost')}
				</div>
			);
			break;
		case 'scope_upgrade':
			line = (
				<Banner variant="warning">
					<div style={styles.bannerRow}>
						<span style={styles.bannerText}>
							{typeLabel}: needs additional access{view.scopes.length > 0 ? ` (${view.scopes.join(', ')})` : ''}
							{view.credential ? <> for <b>{view.credential.name}</b></> : null}
						</span>
						{pickId && (
							<Button variant="secondary" small disabled={inert} onClick={() => onChoose(pickId)}>
								Allow
							</Button>
						)}
						{view.canChoose && trigger('Change…', 'ghost')}
					</div>
				</Banner>
			);
			break;
		case 'add':
			line = (
				<Banner variant="warning">
					<div style={styles.bannerRow}>
						<span style={styles.bannerText}>No {typeLabel} credential yet</span>
						<Button variant="secondary" small disabled={inert} onClick={onAdd}>
							Add credential…
						</Button>
					</div>
				</Banner>
			);
			break;
		default:
			// Two or more to choose from, or the one the automatic pick could not record
			line = (
				<Banner variant="warning">
					<div style={styles.bannerRow}>
						<span style={styles.bannerText}>Choose the {typeLabel} credential this node uses</span>
						{trigger('Choose…', 'secondary')}
					</div>
				</Banner>
			);
	}

	return (
		<div style={styles.block} role="group" aria-labelledby={labelId}>
			<div id={labelId} style={styles.label}>
				Credential
			</div>
			{line}

			{/* A reload that failed after an answer was shown: the answer stays, with why and Retry. */}
			{loadError && (
				<div style={styles.errorGap}>
					<Banner variant="error">
						<div style={styles.bannerRow}>
							<span style={styles.bannerText}>Could not refresh your {typeLabel} credentials: {loadError}</span>
							<Button variant="secondary" small disabled={inert} onClick={onRetry}>
								Retry
							</Button>
						</div>
					</Banner>
				</div>
			)}

			{actionError && (
				<div style={styles.errorGap}>
					<Banner variant="error">{actionError}</Banner>
				</div>
			)}

			{/* A disabled line keeps its dropdown closed, even one opened before. */}
			<CredentialMenu anchorRef={anchorRef} open={menuOpen && !inert} disabled={inert} onClose={onCloseMenu} typeLabel={typeLabel} usable={snapshot.usable} pickId={pickId} onChoose={(credential) => onChoose(credential.id)} onAdd={onAdd} />
		</div>
	);
}

// =============================================================================
// THE DROPDOWN
// =============================================================================

/** Props for {@link CredentialMenu}. */
interface ICredentialMenuProps {
	/** The trigger's wrapper. */
	anchorRef: RefObject<HTMLElement | null>;
	/** Whether the dropdown is open. */
	open: boolean;
	/** No choice may be made: every item is inert. */
	disabled: boolean;
	/** Closes it (outside click, Escape, Tab). */
	onClose: () => void;
	/** The credential type's display word. */
	typeLabel: string;
	/** The credentials the person may pick. */
	usable: CredentialSummary[];
	/** The picked credential's id. */
	pickId?: string;
	/** Picks a credential. */
	onChoose: (credential: CredentialSummary) => void;
	/** Opens the Add dialog. */
	onAdd: () => void;
}

/**
 * The credential dropdown: grouped Yours / Team <name> / Org <name>, the
 * picked one checked, "+ Add credential…" last. Keyboard: focus lands on the
 * first item, arrows and Home / End move, Enter / Space choose, Tab closes,
 * and focus returns to the trigger.
 *
 * @param props - {@link ICredentialMenuProps}.
 * @returns The popup (nothing while closed).
 */
function CredentialMenu({ anchorRef, open, disabled, onClose, typeLabel, usable, pickId, onChoose, onAdd }: ICredentialMenuProps): ReactElement {
	const menuRef = useRef<HTMLDivElement>(null);
	const groups = useMemo(() => groupCredentials(usable), [usable]);

	/** The enabled, focusable items in order. */
	const enabledItems = (): HTMLElement[] => Array.from(menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitemradio"]:not([aria-disabled="true"]), [role="menuitem"]:not([aria-disabled="true"])') ?? []);

	// Focus moves to the first item once AnchoredPopup has placed the menu, and
	// back to the trigger when it closes, so the choice needs no pointer
	const movedFocus = useRef(false);
	useEffect(() => {
		if (open) {
			const frame = requestAnimationFrame(() => {
				const first = enabledItems()[0];
				if (first) {
					first.focus();
					movedFocus.current = true;
				}
			});
			return () => cancelAnimationFrame(frame);
		}
		if (movedFocus.current) {
			movedFocus.current = false;
			anchorRef.current?.querySelector<HTMLElement>('button')?.focus();
		}
		return undefined;
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [open]);

	/** Arrow / Home / End move between enabled items; Enter / Space activate; Tab closes. */
	const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>): void => {
		const items = enabledItems();
		if (items.length === 0) return;
		const current = items.indexOf(document.activeElement as HTMLElement);
		const focusAt = (index: number): void => items[(index + items.length) % items.length]?.focus();
		switch (event.key) {
			case 'ArrowDown':
				event.preventDefault();
				focusAt(current + 1);
				break;
			case 'ArrowUp':
				event.preventDefault();
				focusAt(current - 1);
				break;
			case 'Home':
				event.preventDefault();
				focusAt(0);
				break;
			case 'End':
				event.preventDefault();
				focusAt(items.length - 1);
				break;
			case 'Enter':
			case ' ':
				event.preventDefault();
				(document.activeElement as HTMLElement | null)?.click();
				break;
			case 'Tab':
				onClose();
				break;
			default:
				break;
		}
	};

	return (
		<AnchoredPopup anchorRef={anchorRef} open={open} onClose={onClose} align="end" style={styles.popup}>
			<div ref={menuRef} role="menu" aria-label={`${typeLabel} credentials`} onKeyDown={handleKeyDown}>
				{groups.map((group) => (
					<div key={group.key} role="group" aria-label={group.label}>
						<div style={styles.groupLabel} aria-hidden="true">
							{group.label}
						</div>
						{group.items.map((credential) => {
							// A disabled credential is listed so its absence is not a mystery, but cannot be chosen;
							// nor can any credential while the line itself is disabled
							const unavailable = credential.status === 'disabled' || disabled;
							const picked = credential.id === pickId;
							// The shell's PopupRow is neither focusable nor a menu item: this wrapper adds both, as MoreMenu does
							return (
								<div key={credential.id} role="menuitemradio" aria-checked={picked} aria-disabled={unavailable || undefined} tabIndex={unavailable ? -1 : 0} style={unavailable ? { ...styles.item, ...styles.inert } : styles.item} onClick={() => !unavailable && onChoose(credential)}>
									<PopupRow>
										<span style={styles.check}>{picked ? <Check size={14} aria-hidden="true" /> : null}</span>
										<span style={styles.itemName}>{credential.name}</span>
										<span style={styles.itemMeta}>{credential.status === 'disabled' ? 'disabled' : credential.origin}</span>
									</PopupRow>
								</div>
							);
						})}
					</div>
				))}
				{groups.length > 0 && <div style={styles.divider} role="separator" />}
				{/* Focusable menu-item wrapper around the shell's PopupRow, as above. */}
				<div role="menuitem" aria-disabled={disabled || undefined} tabIndex={disabled ? -1 : 0} style={disabled ? { ...styles.item, ...styles.inert } : styles.item} onClick={() => !disabled && onAdd()}>
					<PopupRow>
						<span style={styles.check} />
						<span>+ Add credential…</span>
					</PopupRow>
				</div>
			</div>
		</AnchoredPopup>
	);
}
