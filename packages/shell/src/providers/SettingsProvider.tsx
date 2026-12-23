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

// =============================================================================
// SETTINGS PAGE — VSCode-style settings editor rendered from the registry
// =============================================================================
//
// Declarations come from the settings registry (each desktop app's
// contributes.configuration flattened by WorkspaceContext); values are the
// per-user overrides in .workspace/settings.json (deltas only — defaults live
// in the schemas).
//
// Behaviour (per the approved design):
// - Look: the active app's (useShellLook), the sections are the same in
//   both. 'vscode' (the default) is a settings editor: the title, a search
//   bar, a SidebarMenu whose groups expand (dev tools under "Rocket
//   Builder"), then the section under its title; under 600px of its own
//   width the SidebarMenu is one dropdown above the section. 'desktop' is
//   the Desktop's floating window: Settings' own nav (components/settings/SettingsNav), each
//   group under its label, and one head band "<Group> · <Section>"; under
//   600px of its OWN width it shows the section list first, then one section
//   with a back arrow. One stylesheet (components/settings/settingsStyles),
//   coloured only from the --rr-* theme tokens, so each host's own theme
//   shows through. Selecting a section shows ONLY that section's settings.
// - SettingsPage (exported) is host-feedable: the cloud's SettingsProvider
//   wraps it over useWorkspace(); VS Code feeds it mirrored stores and
//   injects its Connections sections. Rich sections are SELF-MANAGED
//   (their own footer/apply semantics) and never touch the schema draft.
//   Beside the host's own, the page merges every REGISTERED section source
//   (registerSettingsSections), and a rich section may carry a nav count,
//   severity and icon (a group's header totals its members' counts). The
//   shell registers one source itself as this module loads (its import of
//   settingsBuiltins): Agent Connections, so every host's page lists it with
//   no app loaded first.
// - store routing: 'host'-scoped entries read/write through the hostStore
//   adapter (hidden entirely when the host provides none); everything else
//   rides updateSetting into the workspace.
// - Search: switches to a cross-app results view spanning all sections.
// - Rows: "<Section>: <Derived Label>" — labels derive from the key, there is
//   no label field.  Description carries a muted "Default: x" hint.
// - Modified indicator: accent bar when the key is present in the overrides;
//   per-row gear menu offers Reset to default (deletes the key) and
//   Copy Setting ID.
// - Edits are BUFFERED in a local draft (the DetailPanel edit-mode pattern):
//   a bottom Save/Cancel footer appears once the draft diverges from the
//   committed overrides. Save commits each changed key via updateSetting
//   (deltas-only — a value equal to the schema default deletes the override);
//   Cancel discards the draft.
//
// =============================================================================

import React, { useState, useMemo, useCallback, useContext, useEffect, useLayoutEffect, useRef, useSyncExternalStore } from 'react';
import type { CSSProperties } from 'react';
import { ArrowLeft, Search, X } from 'lucide-react';
import { ContentHeader } from '../components/content-header/ContentHeader';
import { SidebarMenu } from '../components/sidebar-menu/SidebarMenu';
import { Button } from '../components/button/Button';
import { Card } from '../components/card/Card';
import { Checkbox } from '../components/checkbox/Checkbox';
import { FIELD_RING_CLASS, InputField } from '../components/input-field/InputField';
import { SelectMenu } from '../components/select-menu/SelectMenu';
import type { ISelectMenuOption } from '../components/select-menu/SelectMenu';
import { useShellLook, useWorkspace } from '../components/workspace/WorkspaceContext';
import { getRegisteredSettingsSections, onRegisteredSettingsSectionsChanged } from '../components/workspace/settingsSections';
import { useShellConnection } from '../connection/ConnectionContext';
import { ConnectionManager } from '../connection/connection';
import { PLATFORM_APP_ID, PLATFORM_APP_NAME } from '../modules/billing/platform';
import { ThemeCard } from '../components/settings/AppearanceCards';
import { labelFromKey, settingStoreOf } from '../components/workspace/settingsRegistry';
import type { RegistryEntry, RegistrySection, SettingsRegistry } from '../components/workspace/settingsRegistry';
import type { SettingValue } from '../components/workspace/types';
import { SettingsNav } from '../components/settings/SettingsNav';
import { SettingsCloseContext } from '../components/settings/SettingsCloseContext';
import { RowMenu } from '../components/settings/SettingsParts';
import { injectSettingsStyles } from '../components/settings/settingsStyles';
import { mergeSettingsSections } from '../components/settings/settingsMerge';
import { getSettingsDeep, onSettingsDeep, setSettingsDeep } from '../components/settings/settingsDeep';
import { installKeyboardMode } from '../util/keyboardMode';
import { Banner } from '../components/banner/Banner';
import type { ViewMenu, ViewMenuEntry } from '../types/viewMenu';
import { buildSettingsNav } from '../components/workspace/settingsNav';
import AccountProvider from './AccountProvider';
import { switchGuardOf } from '../modules/account/WorkspaceSettings';
import { useAuthUser } from '../hooks/useAuthUser';
import { lockedAppId } from '../util/devGate';
import { telemetryEnabled } from '../telemetry/host';
import { getConsentState } from '../telemetry/consentState';
import { privacySectionVisible } from '../telemetry/consentUi';
import { PrivacyPanel } from '../telemetry/PrivacyPanel';
// The shell's built-in section sources (Agent Connections), registered as
// this module, which every SettingsPage comes from, loads.
import './settingsBuiltins';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Manifest `mode` values meaning the app REQUIRES payment. A free app
 *  (mode 'free' or absent) never banners, whatever a local engine stamps
 *  into appStatus. */
const PAID_MODES = new Set(['paywall', 'subscription']);

/** Account-row statuses meaning the payment is ACTIVE — no banner. */
const SUBSCRIPTION_ACTIVE = new Set(['subscribed', 'trialing']);

/** Below this width (the page's own) the page shows its list, then one section. */
const NARROW_BELOW = 600;

/** The settings nav's accessible name in every look (the narrow swap finds the nav by it). */
const NAV_LABEL = 'Settings sections';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	rowLabel: {
		fontSize: 13,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
		paddingRight: 34,
	} as CSSProperties,
	rowDesc: {
		margin: '4px 0 8px 0',
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
		lineHeight: 1.45,
		maxWidth: 640,
	} as CSSProperties,
	rowDefaultHint: {
		color: 'var(--rr-text-disabled)',
	} as CSSProperties,
	requiredBadge: {
		marginLeft: 6,
		fontSize: 11,
		fontWeight: 600,
		color: 'var(--rr-color-error)',
	} as CSSProperties,
	control: {
		maxWidth: 400,
	} as CSSProperties,
	checkRow: {
		display: 'flex',
		alignItems: 'flex-start',
		maxWidth: 640,
		marginTop: 6,
	} as CSSProperties,
	noResults: {
		padding: '40px 0',
		textAlign: 'center',
		color: 'var(--rr-text-secondary)',
		fontSize: 13,
	} as CSSProperties,
};

// =============================================================================
// SETTING ROW
// =============================================================================

/**
 * Renders a single setting: "<Section>: <Derived Label>", description with a
 * muted default hint, the schema-appropriate control, a modified accent bar,
 * and a gear menu (Reset to default / Copy Setting ID).
 *
 * Control selection by schema:
 * - `enum`                        — dropdown of the fixed choices
 * - `type: 'boolean'`             — checkbox with inline description
 * - `type: 'number' | 'integer'`  — numeric input
 * - `format: 'rocketride.service'`— service dropdown from the cached catalog
 * - otherwise (any other format)  — text input
 */
const SettingRow: React.FC<{
	category: string;
	entry: RegistryEntry;
	value: SettingValue | undefined;
	modified: boolean;
	services: Record<string, unknown>;
	onChange: (key: string, value: SettingValue | undefined) => void;
}> = ({ category, entry, value, modified, services, onChange }) => {
	const { key, schema } = entry;
	const label = labelFromKey(key);
	const description = schema.description ?? schema.markdownDescription ?? '';

	// ── Default hint appended to the description ──────────────────────────
	// Enum defaults show their friendly enumDescriptions label when declared
	const defaultEnumIndex = schema.enum && schema.default !== undefined ? schema.enum.findIndex((opt) => String(opt) === String(schema.default)) : -1;
	const defaultText = defaultEnumIndex >= 0 ? (schema.enumDescriptions?.[defaultEnumIndex] ?? String(schema.default)) : String(schema.default);
	const defaultHint = schema.default !== undefined && schema.default !== '' ? <span style={styles.rowDefaultHint}> Default: {defaultText}</span> : null;

	// ── Header: "<Section>: <Label>" + required badge ─────────────────────
	const header = (
		<div style={styles.rowLabel}>
			<span className="rr-set-srow-cat">{category}: </span>
			{label}
			{schema.required && (value === undefined || value === '') && <span style={styles.requiredBadge}>Required</span>}
		</div>
	);

	// ── Gear menu (shared by all control types); shown on hover ──────────
	const gear = (
		<div className="rr-set-gear">
			<RowMenu
				label="More actions"
				title="More actions"
				className="rr-set-gear-btn"
				icon={
					<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
						<path fill="currentColor" d="M9.1 4.4l.6-2.4H6.3l.6 2.4-1.2.7-2.1-1.2-1.7 3 2.1 1.2v1.8l-2.1 1.2 1.7 3 2.1-1.2 1.2.7-.6 2.4h3.4l-.6-2.4 1.2-.7 2.1 1.2 1.7-3-2.1-1.2V7.9l2.1-1.2-1.7-3-2.1 1.2zM8 10.3a2.3 2.3 0 110-4.6 2.3 2.3 0 010 4.6z" />
					</svg>
				}
				items={[
					{ label: 'Reset to default', disabled: !modified, onPick: () => onChange(key, undefined) },
					{ label: 'Copy Setting ID', onPick: () => void navigator.clipboard?.writeText(key).catch(() => {}) },
				]}
			/>
		</div>
	);

	// ── Control by schema type/format ─────────────────────────────────────
	let control: React.ReactNode;

	if (schema.type === 'boolean') {
		// Boolean: checkbox with the description inline (VSCode-style)
		control = (
			<div style={styles.checkRow}>
				<Checkbox checked={Boolean(value)} onChange={(on) => onChange(key, on)} aria-label={label} />
				<p style={{ ...styles.rowDesc, margin: '0 0 0 8px' }}>
					{description}
					{defaultHint}
				</p>
			</div>
		);
	} else if (schema.enum) {
		// Enum: dropdown of fixed choices — option text prefers the aligned
		// enumDescriptions entry (friendly label) over the raw value. Numeric
		// schemas store the selected value as a number, not its string form.
		const coerceEnum = (raw: string): SettingValue => (schema.type === 'integer' || schema.type === 'number' ? Number(raw) : raw);
		const options: ISelectMenuOption[] = schema.enum.map((opt, i) => ({ id: String(opt), label: schema.enumDescriptions?.[i] ?? String(opt), selected: String(opt) === String(value ?? '') }));
		control = (
			<div style={styles.control}>
				<SelectMenu value={options.find((o) => o.selected)?.label} options={options} onSelect={(id) => onChange(key, coerceEnum(id))} />
			</div>
		);
	} else if (schema.format === 'rocketride.service') {
		// Service: dropdown from the cached service catalog, filtered by classType
		const filtered = Object.entries(services).filter(([, svc]) => {
			if (!schema.classType) return true;
			const ct = (svc as { classType?: string | string[] })?.classType;
			return Array.isArray(ct) ? ct.includes(schema.classType) : ct === schema.classType;
		});
		const options: ISelectMenuOption[] = filtered.length
			? filtered.map(([svcKey, svc]) => ({ id: svcKey, label: (svc as { title?: string })?.title ?? svcKey, selected: svcKey === String(value ?? '') }))
			: [{ id: '', label: 'No services available', disabled: true }];
		control = (
			<div style={styles.control}>
				<SelectMenu value={options.find((o) => o.selected)?.label} placeholder={filtered.length ? undefined : 'No services available'} options={options} onSelect={(id) => onChange(key, id)} />
			</div>
		);
	} else if (schema.type === 'number' || schema.type === 'integer') {
		// Number: numeric input; clearing the field resets to default
		control = (
			<InputField
				type="number"
				value={value === undefined ? '' : String(value)}
				onChange={(e) => {
					const raw = e.target.value;
					if (raw === '') {
						onChange(key, undefined);
						return;
					}
					const num = Number(raw);
					if (!Number.isNaN(num)) onChange(key, num);
				}}
				style={{ ...styles.control, maxWidth: 140 }}
			/>
		);
	} else {
		// String (default): plain text input
		control = <InputField type="text" value={String(value ?? '')} onChange={(e) => onChange(key, e.target.value)} placeholder={schema.placeholder} style={styles.control} />;
	}

	return (
		<div className={`rr-set-srow${modified ? ' is-changed' : ''}`} >
			{header}
			{/* Boolean rows carry the description inline next to the checkbox */}
			{schema.type !== 'boolean' && description && (
				<p style={styles.rowDesc}>
					{description}
					{defaultHint}
				</p>
			)}
			{schema.type !== 'boolean' && !description && defaultHint && <p style={styles.rowDesc}>{defaultHint}</p>}
			{control}
			{gear}
		</div>
	);
};

// =============================================================================
// SETTINGS PAGE
// =============================================================================

/**
 * Returns true when a registry entry matches the search query — matched
 * against the full key, the derived label, and the description.
 *
 * @param entry - The registry entry to test.
 * @param query - Lowercase search string.
 */
function matchesSearch(entry: RegistryEntry, query: string): boolean {
	const haystack = `${entry.key} ${labelFromKey(entry.key)} ${entry.schema.description ?? ''}`.toLowerCase();
	return haystack.includes(query);
}

/** One nav entry as a dropdown option: an option takes no colour, so an error says so in words. */
function navOption(entry: ViewMenuEntry): React.ReactNode {
	const notes = [entry.count, entry.severity === 'error' ? 'needs attention' : undefined].filter((n) => n !== undefined);
	return (
		<option key={entry.id} value={entry.id}>
			{notes.length ? `${entry.label} (${notes.join(', ')})` : entry.label}
		</option>
	);
}

/** The HOST's store adapter for 'host'-scoped settings (VS Code config).
 *  Entries declaring `store: 'host'` are HIDDEN when the page has none. */
export interface SettingsHostStore {
	/** The host store's current values (only host-scoped keys). */
	values: Record<string, SettingValue>;
	/** Writes one key (undefined = reset to default). */
	update(key: string, value: SettingValue | undefined): void;
}

/**
 * A host-injected RICH section: a self-managed body (Connections, Account)
 * beside the schema sections. Rich sections own their whole pane INCLUDING
 * any footer (Save & Reconnect, per-card saves) — they never touch the
 * schema draft, and the schema Save/Cancel footer appears independently
 * whenever the draft is dirty.
 */
/** What a rich section's render receives from the page: in-page navigation
 *  and the schema draft's state — so a section can deep-link (the Billing
 *  workspace chip's "change…") and guard actions that must not run over an
 *  unsaved draft (the workspace switch). All optional to use. */
export interface ISettingsRichContext {
	/** Selects another nav section (registry or rich) in place. */
	navigate: (sectionId: string) => void;
	/** Whether the schema draft has unsaved edits right now. */
	isDirty: () => boolean;
	/** Discards the schema draft (the footer Cancel). */
	discardDraft: () => void;
}

export interface SettingsRichSection {
	/** Stable nav id (shares the id space with registry section ids). */
	id: string;
	/** Nav label — also the section's ONLY search-match surface. */
	title: string;
	/** Nav grouping, same semantics as a contribution's group. */
	group?: { id: string; label: string };
	/** Top-level nav position (default 100; lower = higher). A group sits at
	 *  its lowest member's order. */
	order?: number;
	/** Renders the section's whole pane. */
	render: (ctx?: ISettingsRichContext) => React.ReactNode;
	/** Count badge on the section's nav entry (absent = no badge). A group's
	 *  header shows the sum of its members' counts while it is closed. */
	count?: number;
	/** 'error' draws the count badge in --rr-color-error (a group's header
	 *  takes it when any member has it). */
	severity?: 'error';
	/** Leading nav icon (also the glyph the collapsed icon rail shows). */
	icon?: React.ReactNode;
}

/** Props for {@link SettingsPage} — everything a host feeds the page. */
export interface SettingsPageProps {
	/** The flattened settings registry (declarations). */
	registry: SettingsRegistry;
	/** Committed workspace overrides (deltas only, merged across partitions). */
	overrides: Record<string, SettingValue>;
	/** Workspace write (partition-routed by the caller's context). */
	updateSetting: (key: string, value: SettingValue | undefined) => void;
	/** Host store adapter for 'host'-scoped entries (VS Code only). */
	hostStore?: SettingsHostStore;
	/** Host-injected rich sections (Connections, Account). */
	extraSections?: SettingsRichSection[];
	/** Deep link: the nav section to open on mount. */
	initialSectionId?: string;
	/** Host notice rendered under the page heading (the cloud passes its
	 *  signed-out warning here; absent = no banner row). */
	banner?: React.ReactNode;
}

/**
 * The one settings surface, VSCode-style, rendered from the registry — the
 * cloud mounts it via {@link SettingsProvider} (modal overlay), VS Code as an
 * editor tab over its mirrored stores.
 */
export const SettingsPage: React.FC<SettingsPageProps> = ({ registry, overrides, updateSetting, hostStore, extraSections, initialSectionId, banner }) => {
	// ── Committed values: workspace overrides ⊕ host-store values ──────────
	// Host keys are disjoint from workspace keys (the registry routes each key
	// to exactly one store), so the merge cannot collide.
	const committed = useMemo<Record<string, SettingValue>>(
		() => ({ ...overrides, ...(hostStore?.values ?? {}) }),
		[overrides, hostStore?.values],
	);

	/** Whether a key is host-scoped (routes through the hostStore adapter). */
	const isHostKey = useCallback(
		(key: string): boolean => {
			const schema = registry.schemas.get(key);
			return schema !== undefined && settingStoreOf(schema) === 'host';
		},
		[registry],
	);

	// -- Buffered edit model (matches VSCode settings + DetailPanel) -----------
	// Edits collect in a local draft layered over the committed values; the
	// Save/Cancel footer commits or discards them (deltas-only, like updateSetting).
	const [draft, setDraft] = useState<Record<string, SettingValue>>(() => ({ ...committed }));

	// Unsaved edits exist when the draft diverges from the committed values.
	const dirty = useMemo(() => {
		const keys = new Set([...Object.keys(draft), ...Object.keys(committed)]);
		for (const k of keys) {
			if (draft[k] !== committed[k]) return true;
		}
		return false;
	}, [draft, committed]);

	// REBASE the draft when the committed values change externally: unedited
	// keys follow the new committed state, while the user's local edits (keys
	// where the draft diverged from the PREVIOUS committed values — including
	// staged deletions) carry forward on top. A plain "re-sync unless dirty"
	// guard deadlocks on async hydration (VS Code's mirrors replay AFTER
	// mount: committed gains keys, the empty draft reads as "dirty", and the
	// guard then refuses to ever re-sync), and a plain reset would clobber
	// in-progress edits when a background update lands mid-edit.
	const prevCommittedRef = useRef(committed);
	useEffect(() => {
		const prev = prevCommittedRef.current;
		if (prev === committed) return;
		prevCommittedRef.current = committed;
		setDraft((d) => {
			const next = { ...committed };
			const keys = new Set([...Object.keys(d), ...Object.keys(prev)]);
			for (const k of keys) {
				if (d[k] !== prev[k]) {
					// A local edit: keep the drafted value (or the staged deletion).
					if (k in d) next[k] = d[k];
					else delete next[k];
				}
			}
			return next;
		});
	}, [committed]);

	/**
	 * Stage a setting change in the draft with deltas-only semantics: a value
	 * equal to the schema default (or undefined) drops the key entirely.
	 */
	const handleDraftChange = useCallback(
		(key: string, value: SettingValue | undefined) => {
			setDraft((prev) => {
				const next = { ...prev };
				const def = registry.defaults[key];
				if (value === undefined || value === def) delete next[key];
				else next[key] = value;
				return next;
			});
		},
		[registry]
	);

	/** Commits ONE key to its store (host adapter or the workspace). */
	const commitKey = useCallback(
		(key: string, value: SettingValue | undefined) => {
			if (isHostKey(key)) hostStore?.update(key, value);
			else updateSetting(key, value);
		},
		[isHostKey, hostStore, updateSetting]
	);

	/** Commit the draft: write changed keys and reset removed keys to their default. */
	const handleSave = useCallback(() => {
		Object.keys(draft).forEach((k) => {
			if (draft[k] !== committed[k]) commitKey(k, draft[k]);
		});
		Object.keys(committed).forEach((k) => {
			if (!(k in draft)) commitKey(k, undefined);
		});
	}, [draft, committed, commitKey]);

	/** Discard the draft, reverting every control to the committed values. */
	const handleCancel = useCallback(() => setDraft({ ...committed }), [committed]);

	/**
	 * The typed effective value of a key: the raw draft value when present,
	 * otherwise the schema default.  The controls need the TYPED value (a
	 * boolean checkbox, a numeric input).
	 *
	 * @param key - The full dotted setting key.
	 * @returns The effective value, or undefined when neither is set.
	 */
	const effectiveValue = useCallback(
		(key: string): SettingValue | undefined => {
			return key in draft ? draft[key] : registry.schemas.get(key)?.default;
		},
		[draft, registry]
	);
	const { client } = useShellConnection();
	const [search, setSearch] = useState('');
	const [selectedNav, setSelectedNav] = useState<string | null>(initialSectionId ?? null);
	// A deep link can arrive while the page is LIVE (VS Code's open command
	// re-fires with new focus args; the auth-error flow retargets Development)
	// — follow it without a remount, so an unsaved draft survives.
	useEffect(() => {
		if (!initialSectionId) return;
		setSelectedNav(initialSectionId);
		setListOpen(false);
	}, [initialSectionId]);

	// ── Look: the stylesheet, keyboard focus rings, and the dialog's close ──
	// How the page is drawn: the active app's look, read from the shell
	const desk = useShellLook() === 'desktop';
	injectSettingsStyles();
	useEffect(installKeyboardMode, []);
	const closeDialog = useContext(SettingsCloseContext);

	// ── Narrow layout: keyed off the page's own width ──
	// Under 600px the Desktop's look shows the section list first, then one
	// section with a back arrow; the settings editor's look puts its nav in
	// one dropdown above the section. Measured on mount, when the look changes,
	// and on every window resize (no ResizeObserver on older browsers).
	const rootRef = useRef<HTMLDivElement>(null);
	const [narrow, setMeasuredNarrow] = useState(false);
	// In the Desktop's narrow layout: whether the list shows (a deep link opens its section)
	const [listOpen, setListOpen] = useState(!initialSectionId);
	// The settings editor's dropdown and side nav swap at the change: focus in the one leaving moves to the other
	const navHadFocus = useRef(false);
	useLayoutEffect(() => {
		if (typeof window === 'undefined') return undefined;
		const measure = (): void => {
			const width = rootRef.current?.offsetWidth ?? 0;
			if (width <= 0) return;
			navHadFocus.current = !!rootRef.current?.querySelector(`nav[aria-label="${NAV_LABEL}"]`)?.contains(document.activeElement);
			setMeasuredNarrow(width < NARROW_BELOW);
		};
		measure();
		window.addEventListener('resize', measure);
		return () => window.removeEventListener('resize', measure);
	}, [desk]);
	useLayoutEffect(() => {
		if (!navHadFocus.current) return;
		navHadFocus.current = false;
		const nav = rootRef.current?.querySelector(`nav[aria-label="${NAV_LABEL}"]`);
		if (!nav || nav.contains(document.activeElement)) return;
		const target = nav.querySelector<HTMLElement>('select') ?? nav.querySelector<HTMLElement>('[aria-current="true"]') ?? nav.querySelector<HTMLElement>('[tabindex="0"]');
		target?.focus();
	}, [narrow]);

	// ── Subscription banner (fully data-driven) ─────────────────────────────
	// A section advertises a subscription when any app it belongs to — its
	// contributors OR its storage owner (builtin tool sections store into the
	// subscribable product app) — has an account row whose appStatus says
	// "requires a subscription that is not active". No app ids are hardcoded;
	// a pinned store tool needing a subscription banners its own section.
	const accountApps: any[] = client?.getAccountInfo()?.apps ?? [];

	/** The app row a section's banner advertises, or undefined for none. */
	const subscriptionAppOf = useCallback(
		(sec: RegistrySection): any | undefined => {
			const ids = new Set<string>(sec.appIds);
			for (const entry of sec.entries) ids.add(entry.owner);
			for (const id of ids) {
				const row = accountApps.find((a) => a.id === id);
				// Banner = the app REQUIRES payment (manifest mode) and this
				// account's relationship to it is not active (appStatus).
				if (row && PAID_MODES.has(row.mode) && !SUBSCRIPTION_ACTIVE.has(row.appStatus)) return row;
			}
			return undefined;
		},
		[accountApps],
	);

	/** Opens the checkout modal via the shell:subscribe event. */
	const handleSubscribe = useCallback((app: any) => {
		// The SDK AppManifestEntry structurally satisfies the minimal
		// ShellAppEntry contract, so it is passed directly.
		ConnectionManager.getInstance().emit('shell:subscribe', { app });
	}, []);

	// ── Services from cached catalog (for format 'rocketride.service') ────
	const [services, setServices] = useState<Record<string, unknown>>({});

	useEffect(() => {
		// Read initial cached value
		const cached = ConnectionManager.getInstance().getCachedServices();
		setServices(cached.services);
		// Subscribe to updates (lazy fetch fires if cache was empty)
		return ConnectionManager.getInstance().on('shell:servicesUpdated', ({ services: s }) => {
			setServices(s);
		});
	}, []);

	// ── Renderable sections ────────────────────────────────────────────────
	// Host-scoped entries are HIDDEN when the page has no host adapter (the
	// registry's shells filter removes them on foreign editions first — this
	// is the belt-and-braces for a same-edition page without the adapter).
	const sections = useMemo<RegistrySection[]>(() => {
		const all = registry.sections;
		if (hostStore) return all;
		return all
			.map((sec) => ({ ...sec, entries: sec.entries.filter((e) => settingStoreOf(e.schema) !== 'host') }))
			.filter((sec) => sec.entries.length > 0);
	}, [registry, hostStore]);
	// Rich sections: the host's own, then every registered source's (a pane
	// built outside the shell reaches both hosts this way). A registered
	// section with a host section's id stands in for it while it is
	// registered (an app's own Appearance). The registry's snapshot is
	// stable between changes, so the merge re-runs only on one.
	const registeredSections = useSyncExternalStore(onRegisteredSettingsSectionsChanged, getRegisteredSettingsSections, getRegisteredSettingsSections);
	const richSections = useMemo<SettingsRichSection[]>(() => mergeSettingsSections(extraSections ?? [], registeredSections), [extraSections, registeredSections]);
	const query = search.toLowerCase().trim();

	// ── Nav menu: sections + rich sections, group-folded and ORDERED ───────
	// The rules (grouping, order then label, counts and icons, a group's
	// total) live in buildSettingsNav, where they are tested.
	const navMenu = useMemo<ViewMenu>(() => buildSettingsNav([...sections, ...richSections]), [sections, richSections]);

	// The selected section — defaults to the first, falls back when apps change
	const effectiveNav = useMemo(() => {
		const known = (id: string): boolean => sections.some((s) => s.id === id) || richSections.some((r) => r.id === id);
		if (selectedNav && known(selectedNav)) return selectedNav;
		// Otherwise the first section the nav lists (Account > Profile where there is one)
		const first = navMenu.entries[0];
		return (first?.children ? first.children[0]?.id : first?.id) ?? null;
	}, [selectedNav, sections, richSections, navMenu]);

	/** The selected RICH section, when the nav points at one. */
	const activeRich = useMemo(() => (query ? undefined : richSections.find((r) => r.id === effectiveNav)), [richSections, effectiveNav, query]);

	// ── Rich-section context: in-page nav + the draft's state ───────────────
	// Stable identity (dirty read through a ref) so a render-prop consumer
	// isn't re-created per keystroke in an unrelated schema section.
	const dirtyRef = useRef(dirty);
	dirtyRef.current = dirty;
	const richCtx = useMemo<ISettingsRichContext>(() => ({
		navigate: (sectionId: string) => {
			setSearch('');
			setSelectedNav(sectionId);
		},
		isDirty: () => dirtyRef.current,
		discardDraft: handleCancel,
	}), [handleCancel]);


	// Visible sections: search spans ALL sections; otherwise only the selected
	// section renders — each nav entry is its own page.
	const visibleSections = useMemo<RegistrySection[]>(() => {
		if (query) {
			return sections.map((sec) => ({ ...sec, entries: sec.entries.filter((e) => matchesSearch(e, query)) })).filter((sec) => sec.entries.length > 0);
		}
		if (activeRich) return [];
		return sections.filter((sec) => sec.id === effectiveNav);
	}, [sections, effectiveNav, query, activeRich]);

	// Rich sections match a search on their TITLE only, rendered as nav cards.
	const richMatches = useMemo(() => (query ? richSections.filter((r) => r.title.toLowerCase().includes(query)) : []), [richSections, query]);

	// Total match count shown next to the search box while searching
	const matchCount = useMemo(
		() => (query ? visibleSections.reduce((n, sec) => n + sec.entries.length, 0) + richMatches.length : 0),
		[query, visibleSections, richMatches],
	);

	// Bumped on every nav pick: the pane remounts at its top, so picking the
	// open section again leaves a page one level down (a team's page)
	const [navPick, setNavPick] = useState(0);

	/** Selecting a section exits search mode and shows only that pane. */
	const handleNavSelect = useCallback((id: string) => {
		// A SidebarMenu group parent only expands: it is not a page
		if (id.startsWith('group:')) return;
		setSettingsDeep(null);
		setNavPick((n) => n + 1);
		setSelectedNav(id);
		setSearch('');
		setListOpen(false);
	}, []);

	const hasAny = visibleSections.length > 0 || richMatches.length > 0 || activeRich !== undefined;

	// The banner app for the CURRENT view: the selected section's (or, while
	// searching, the first matched section that advertises one). Sections of
	// apps that are free, auth-only, or actively subscribed banner nothing —
	// a subscription banner only ever sits on the pages of the thing being
	// subscribed to (Rod, 2026-10-25).
	const bannerApp = useMemo(() => {
		const current = query ? visibleSections : sections.filter((sec) => sec.id === effectiveNav);
		for (const sec of current) {
			const app = subscriptionAppOf(sec);
			if (app) return app;
		}
		return undefined;
	}, [query, visibleSections, sections, effectiveNav, subscriptionAppOf]);

	// The head band's words: "<Group> · <Section>", or the section alone
	const headTitle = useMemo(() => {
		if (query) return 'Search';
		for (const entry of navMenu.entries) {
			if (entry.id === effectiveNav) return entry.label;
			const child = entry.children?.find((c) => c.id === effectiveNav);
			// A section named for its group ("Workspaces" in Workspace) needs no prefix
			if (child) return child.label.startsWith(entry.label) ? child.label : `${entry.label} · ${child.label}`;
		}
		return '';
	}, [navMenu, effectiveNav, query]);

	// Narrow: the list shows until a section is picked; a search shows its results under the search box
	const showList = desk && narrow && listOpen;
	// A section's page one level down (a team's page): the back arrow goes up one level, on a wide window too
	const deepStep = useSyncExternalStore(onSettingsDeep, getSettingsDeep, getSettingsDeep);
	// The page one level down may name itself in the head band ("Agent Connections · OpenAI")
	const groupOfActive = navMenu.entries.find((entry) => entry.children?.some((c) => c.id === effectiveNav));
	const shownTitle = deepStep?.title && !query ? (groupOfActive ? `${groupOfActive.label} · ${deepStep.title}` : deepStep.title) : headTitle;
	const rootClass = `rr-set${desk ? ' is-desk' : ''}${deepStep && !query ? ' is-deep' : ''}${narrow ? ' is-narrow' : ''}${showList ? ' is-list' : ''}${desk && narrow && query ? ' is-finding' : ''}${closeDialog ? ' has-close' : ''}`;
	/** Whether the dialog may close: unsaved edits are discarded only when the person says so. */
	const mayClose = (): boolean => !dirty || window.confirm('You have unsaved settings changes. Discard them and close Settings?');
	/** Escape closes the dialog (the overlay's own listener) once mayClose allows; an open row menu stops it first. */
	const handleKeyDown = (e: React.KeyboardEvent): void => {
		if (e.key !== 'Escape' || !closeDialog || mayClose()) return;
		e.stopPropagation();
	};
	const closeButton = (className = '') =>
		closeDialog ? (
			// The span carries only the layout class that shows or hides it (narrow, nav)
			<span className={className || undefined}>
				<Button variant="ghost" onClick={() => mayClose() && closeDialog()} ariaLabel="Close settings" title="Close">
					<X size={18} />
				</Button>
			</span>
		) : null;
	// One level up from a section's own page; in the narrow list, back to the list
	const backButton = (
		// The span carries only the layout class that shows it (a deep page, narrow)
		<span className="rr-set-back">
			<Button
				variant="ghost"
				onClick={() => {
					if (deepStep && !query) {
						deepStep.back();
						return;
					}
					setSearch('');
					setListOpen(true);
				}}
				ariaLabel={deepStep && !query ? deepStep.label : 'All settings'}
				title={deepStep && !query ? deepStep.label : 'All settings'}
			>
				<ArrowLeft size={18} />
			</Button>
		</span>
	);

	// ── The section: the same in both looks ─────────────────────────────────
	const section = (
		<div className="rr-set-scroll">
			<div className="rr-set-body">
				{/* The settings editor names a rich section above it (the Desktop's head band does there) */}
				{!desk && activeRich && (
					<div className="rr-set-title">
						{backButton}
						<h3 tabIndex={-1}>{shownTitle}</h3>
					</div>
				)}

				{banner}

				{/* Subscribe prompt: data-driven off the section's app rows */}
				{bannerApp && (
					<div className="rr-set-top">
						<Card>
							<div className="rr-set-row">
								<div className="rr-set-row-main">{bannerApp.name ?? bannerApp.id} requires a subscription. These settings apply once it is active.</div>
								<Button variant="primary" onClick={() => handleSubscribe(bannerApp)}>
									Subscribe to {bannerApp.name ?? 'RocketRide'}
								</Button>
							</div>
						</Card>
					</div>
				)}

				{!hasAny && <div style={styles.noResults}>{query ? 'No settings matched your search.' : 'No settings defined.'}</div>}

				{/* A selected RICH section owns the whole pane (its own footer
				    included); the schema footer below still appears when the
				    DRAFT is dirty, so pending schema edits are never stranded.
				    Keyed by section id (and nav pick): several rich sections render the same
				    provider component at this position, and without a key
				    React would reuse one instance across navigation, keeping
				    the previous section's state and effects. */}
				{activeRich && <React.Fragment key={`${activeRich.id}:${navPick}`}>{activeRich.render(richCtx)}</React.Fragment>}

				{/* Rich sections matching a search: one row each, to open it. */}
				{richMatches.length > 0 && (
					<div className="rr-set-top">
						<Card>
							{richMatches.map((rich) => (
								<div key={rich.id} className="rr-set-row">
									<div className="rr-set-row-main">
										<b>{rich.title}</b>
									</div>
									<Button variant="secondary" onClick={() => handleNavSelect(rich.id)}>
										Open
									</Button>
								</div>
							))}
						</Card>
					</div>
				)}

				{visibleSections.map((sec) => (
					<section key={sec.id}>
						{/* The section's name and apps; the Desktop's head band names a single section */}
						{(query || !desk) && (
							<div className="rr-set-sechead">
								<b>{sec.title}</b>
								<span>{sec.appIds.join(', ')}</span>
							</div>
						)}
						{desk ? (
							<Card>
								{sec.entries.map((entry) => (
									<SettingRow key={entry.key} category={sec.title} entry={entry} value={effectiveValue(entry.key)} modified={entry.key in draft} services={services} onChange={handleDraftChange} />
								))}
							</Card>
						) : (
							sec.entries.map((entry) => <SettingRow key={entry.key} category={sec.title} entry={entry} value={effectiveValue(entry.key)} modified={entry.key in draft} services={services} onChange={handleDraftChange} />)
						)}
					</section>
				))}
			</div>
		</div>
	);

	const footer = dirty && (
		<div className="rr-set-foot">
			<Button variant="secondary" onClick={handleCancel}>
				Cancel
			</Button>
			<Button variant="primary" onClick={handleSave}>
				Save
			</Button>
		</div>
	);

	if (!desk) {
		return (
			<div ref={rootRef} className={rootClass} onKeyDown={handleKeyDown}>
				{/* A deep-app (branded) tab never names the platform: the user is
				    inside ONE app and must not see RocketRide mentioned. */}
				<ContentHeader
					title="Settings"
					subtitle={lockedAppId() ? "Only the values you change are saved. Everything else uses the app's default." : "Preferences for RocketRide and your installed apps. Only the values you change are saved. Everything else uses each app's default."}
					actions={closeButton()}
				/>
				<div className="rr-set-bar">
					<InputField type="text" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search settings" aria-label="Search settings" style={{ maxWidth: 480 }} />
					{query && <span className="rr-set-count">{matchCount} Settings Found</span>}
				</div>
				{/* Narrow: the nav is one dropdown above the section, which takes the full width */}
				{narrow && (
					<nav className="rr-set-bar" aria-label={NAV_LABEL}>
						<select className={FIELD_RING_CLASS} value={query ? '' : (effectiveNav ?? '')} onChange={(e) => handleNavSelect(e.target.value)} aria-label="Settings section">
							{query && (
								<option value="" disabled>
									Search results
								</option>
							)}
							{navMenu.entries.map((entry) =>
								entry.children ? (
									<optgroup key={entry.id} label={entry.label}>
										{entry.children.map(navOption)}
									</optgroup>
								) : (
									navOption(entry)
								)
							)}
						</select>
					</nav>
				)}
				<div className="rr-set-split">
					{!narrow && (
						<nav className="rr-set-side" aria-label={NAV_LABEL}>
							<SidebarMenu menu={navMenu} activeId={query ? '' : (effectiveNav ?? '')} onSelect={handleNavSelect} collapsed={false} />
						</nav>
					)}
					{section}
				</div>
				{footer}
			</div>
		);
	}

	return (
		<div ref={rootRef} className={rootClass} onKeyDown={handleKeyDown}>
			{/* ── Nav: the title, search, then each group ─────────────── */}
			<nav className="rr-set-nav" aria-label={NAV_LABEL}>
				<div className="rr-set-nav-top">
					<h2>Settings</h2>
					{closeButton('rr-set-nav-x')}
					<div className="rr-set-search">
						<Search size={14} aria-hidden="true" />
						<InputField type="text" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search settings" aria-label="Search settings" style={{ width: '100%', paddingLeft: 30 }} />
					</div>
					{query && <p className="rr-set-count">{`${matchCount} ${matchCount === 1 ? 'setting' : 'settings'} found`}</p>}
				</div>
				<div className="rr-set-nav-list">
					<SettingsNav menu={navMenu} activeId={query ? '' : (effectiveNav ?? '')} onSelect={handleNavSelect} />
				</div>
			</nav>

			{/* ── The section: one head band, then its body ───────────── */}
			<div className="rr-set-main">
				<header className="rr-set-head">
					{backButton}
					<h3 tabIndex={-1}>{shownTitle}</h3>
					{closeButton()}
				</header>
				{section}
				{footer}
			</div>
		</div>
	);
};

// =============================================================================
// PROVIDER — the cloud overlay wrapper
// =============================================================================

/** Props for {@link SettingsProvider} (the overlay deep link). */
export interface ISettingsProviderProps {
	/** The nav section to open at (from shell:openOverlay's `section`). */
	initialSectionId?: string;
}

/**
 * Shell-owned settings overlay: {@link SettingsPage} fed from the workspace
 * context (registry, merged overrides, partition-routed updateSetting).
 */
/** The Account group's nav identity (Profile / Billing / API Keys children). */
const ACCOUNT_GROUP = { id: 'account', label: 'Account' };

const SettingsProvider: React.FC<ISettingsProviderProps> = ({ initialSectionId }) => {
	const { settingsRegistry, settingsOverrides, updateSetting } = useWorkspace();
	const authUser = useAuthUser();
	const isSaas = (authUser?.capabilities ?? []).includes('saas');

	// The cloud's rich sections: on SaaS, the Account group (the account
	// overlay collapsed to Profile / Billing / API Keys). Section ids are the
	// deep-link vocabulary the 'account' overlay id maps onto.
	// Nav order (product rule): Account (10),
	// Agent Connections (25, the shell's registered source: settingsBuiltins),
	// Integrations (30, VS Code), Connections (40, VS Code), then every other
	// category at the default (100).
	// Read per render: telemetry can switch off mid-load (its init failed). An
	// acceptance on record keeps the section (and its withdrawal) reachable even
	// while capture is off, a privacy signal at load among the reasons.
	const privacyAvailable = privacySectionVisible(telemetryEnabled(), getConsentState());
	const extraSections = useMemo<SettingsRichSection[]>(() => {
		const sections: SettingsRichSection[] = [];
		// Privacy: the device's analytics-consent record, mirrored from the
		// banner's localStorage state (one key, one transition set). Offered
		// wherever telemetry is live, saas or not: the banner's withdrawal path
		// must exist on every shell that captures. VS Code never gets here (its
		// consent source is the editor's setting, so telemetry is off in the
		// host), and a server serving no telemetry key has nothing to consent to.
		// It is the person's own, so it sits in Account, before Appearance.
		const privacy: SettingsRichSection[] = privacyAvailable ? [{ id: 'privacy', title: 'Privacy', group: ACCOUNT_GROUP, order: 10, render: () => <PrivacyPanel /> }] : [];
		if (isSaas) {
			const onSubscribe = (): void => {
				// Shell.tsx mounts the global CheckoutFlow — the emit is enough.
				// The platform app sells the plans; it is listed for billing staff only, so it is named by id.
				ConnectionManager.getInstance().emit('shell:subscribe', { app: { id: PLATFORM_APP_ID, name: PLATFORM_APP_NAME } } as never);
			};
			sections.push(
				{
					id: 'account:profile', title: 'Profile', group: ACCOUNT_GROUP, order: 10,
					render: (ctx) => <AccountProvider embeddedSection="profile" confirmWorkspaceSwitch={switchGuardOf(ctx)} {...(ctx ? { onNavigateSection: ctx.navigate } : {})} />,
				},
				{
					id: 'account:billing', title: 'Billing', group: ACCOUNT_GROUP, order: 10,
					render: (ctx) => <AccountProvider embeddedSection="billing" onSubscribe={onSubscribe} {...(ctx ? { onNavigateSection: ctx.navigate } : {})} />,
				},
				{
					id: 'account:keys', title: 'API Keys', group: ACCOUNT_GROUP, order: 10,
					render: (ctx) => <AccountProvider embeddedSection="api-keys" {...(ctx ? { onNavigateSection: ctx.navigate } : {})} />,
				},
				...privacy,
				// Appearance: the app's themes. The Desktop gives its own
				// (account:appearance registered by its host) while it is open.
				{
					id: 'account:appearance', title: 'Appearance', group: ACCOUNT_GROUP, order: 10,
					render: () => <ThemeCard />,
				},
			);
			return sections;
		}
		return privacy;
	}, [isSaas, privacyAvailable]);

	// Signed out, the workspace store never writes — changes would apply in
	// memory and vanish on reload. Say so instead of failing silently.
	const signedOutBanner = authUser ? undefined : (
		<div style={{ marginBottom: 16 }}>
			<Banner variant="warning">Signed out — setting changes apply to this session only and are not saved. Sign in to keep them.</Banner>
		</div>
	);

	return <SettingsPage registry={settingsRegistry} overrides={settingsOverrides} updateSetting={updateSetting} extraSections={extraSections} {...(initialSectionId !== undefined ? { initialSectionId } : {})} {...(signedOutBanner !== undefined ? { banner: signedOutBanner } : {})} />;
};

export default SettingsProvider;
