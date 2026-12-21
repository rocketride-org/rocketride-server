// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * TileInfo: the sheet the tile menu's Info opens. The app's icon and name,
 * its description, where it came from ("From Team A."), the main button
 * (Open; for a paid app whose plan ended, Renew the plan or Request
 * permission), Remove, and a last line saying what it is and its version.
 * Where the session can switch versions, the version is a button that lists
 * them.
 *
 * Centred on a computer, a bottom sheet on a phone. Escape, the X and the
 * scrim close it; focus stays inside while it is open and goes back to where
 * it was when it closes.
 */

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Building2, Trash2, Users, X } from 'lucide-react';
import { acquireOverlayLayer, isTopOverlayLayer, releaseOverlayLayer, trapFocus } from '../../components/modal/Modal';
import { AGENT_LABEL, isAgent } from './launch';
import { listNames } from './tileFrom';
import { TileIcon, type TileIconTone } from './TileIcon';
import type { DesktopAdapter, DesktopApp, DesktopVersionOverride, DesktopVersionRow } from './types';

// =============================================================================
// STYLES
// =============================================================================

const STYLE_ID = 'rr-dk-sheet';

/** Class names for the sheet's parts. */
const C = {
	wrap: 'rr-dk-sheet-wrap',
	scrim: 'rr-dk-sheet-scrim',
	sheet: 'rr-dk-sheet',
	open: 'is-open',
	grab: 'rr-dk-sheet-grab',
	x: 'rr-dk-sheet-x',
	body: 'rr-dk-sheet-body',
	top: 'rr-dk-sheet-top',
	h2: 'rr-dk-sheet-h2',
	p: 'rr-dk-sheet-p',
	prov: 'rr-dk-info-prov',
	actions: 'rr-dk-sheet-actions',
	btn: 'rr-dk-btn',
	ink: 'is-ink',
	meta: 'rr-dk-info-meta',
	link: 'rr-dk-info-link',
	versions: 'rr-dk-info-versions',
	version: 'rr-dk-info-version',
} as const;

const EASE = 'cubic-bezier(.2,.8,.2,1)';
const CSS = [
	`.${C.wrap}{position:fixed;top:0;right:0;bottom:0;left:0;z-index:1100;display:flex;align-items:center;justify-content:center;font-family:var(--rr-font-family);color:var(--rr-text-primary)}`,
	`.${C.scrim}{position:absolute;top:0;right:0;bottom:0;left:0;background:rgba(10,10,10,.32);opacity:0;transition:opacity .2s}`,
	`.${C.sheet}{position:relative;display:flex;flex-direction:column;box-sizing:border-box;width:440px;max-width:calc(100% - 32px);max-height:min(86%,720px);min-width:0;border-radius:16px;background:var(--k-panel,#f6f5f1);box-shadow:0 0 0 1px var(--k-line,rgba(10,10,10,.1)),var(--k-lift-lg,0 2px 6px rgba(10,10,10,.08),0 24px 60px rgba(10,10,10,.18));opacity:0;-webkit-transform:translateY(12px) scale(.98);transform:translateY(12px) scale(.98);transition:transform .24s ${EASE},opacity .2s;outline:none}`,
	`.${C.wrap}.${C.open} .${C.scrim}{opacity:1}`,
	`.${C.wrap}.${C.open} .${C.sheet}{opacity:1;-webkit-transform:none;transform:none}`,
	`.${C.grab}{display:none}`,
	`.${C.x}{position:absolute;z-index:1;top:12px;right:12px;display:flex;align-items:center;justify-content:center;width:28px;height:28px;margin:0;padding:0;border:0;border-radius:8px;background:transparent;color:var(--rr-text-secondary);cursor:pointer;outline:none}`,
	`.${C.x}:hover{background:var(--k-soft,rgba(10,10,10,.05));color:var(--rr-text-primary)}`,
	`[data-rr-kbd] .${C.x}:focus,[data-rr-kbd] .${C.btn}:focus,[data-rr-kbd] .${C.link}:focus,[data-rr-kbd] .${C.version}:focus{outline:2px solid var(--rr-border-focus,#0089b8);outline-offset:2px}`,
	`.${C.body}{flex:1;overflow-y:auto;padding:24px;font-size:13px;line-height:1.5;word-wrap:break-word;overflow-wrap:break-word}`,
	`.${C.top}{display:flex;align-items:center;margin-bottom:16px}`,
	`.${C.top}>div{min-width:0;margin-left:12px}`,
	`.${C.h2}{margin:0;padding-right:32px;font-size:18px;font-weight:700;line-height:1.3;letter-spacing:-.3px}`,
	`.${C.p}{margin:0 0 16px;color:var(--rr-text-primary)}`,
	`.${C.prov}{display:flex;align-items:flex-start;margin:0 0 16px;color:var(--rr-text-secondary)}`,
	`.${C.prov}>svg{flex:none;margin:2px 8px 0 0}`,
	`.${C.actions}{display:flex;flex-direction:column;margin-top:16px}`,
	`.${C.sheet} .${C.actions}>*+*{margin-top:8px}`,
	`.${C.btn}{display:flex;align-items:center;justify-content:center;width:100%;height:40px;margin:0;padding:0 12px;box-sizing:border-box;border:1px solid var(--k-line-2,rgba(10,10,10,.2));border-radius:8px;background:var(--k-tile,#fff);color:var(--rr-text-primary);font-family:inherit;font-size:13px;font-weight:600;line-height:1;white-space:nowrap;cursor:pointer;outline:none;transition:background-color .15s,transform .1s,opacity .15s}`,
	`.${C.btn}>svg{flex:none;margin-right:8px}`,
	`.${C.btn}:hover{background:var(--k-panel,#f6f5f1)}`,
	`.${C.btn}:active{-webkit-transform:scale(.97);transform:scale(.97)}`,
	`.${C.btn}.${C.ink}{border-color:var(--k-ink,#0a0a0a);background:var(--k-ink,#0a0a0a);color:var(--k-on-ink,#f0efe9)}`,
	`.${C.btn}.${C.ink}:hover{opacity:.88}`,
	`.${C.meta}{margin:24px 0 0;font-size:12px;line-height:1.7;color:var(--rr-text-secondary)}`,
	`.${C.link}{display:inline;margin:0;padding:0;border:0;border-bottom:1px dashed currentColor;background:transparent;color:inherit;font:inherit;cursor:pointer;outline:none}`,
	`.${C.link}:hover{color:var(--rr-text-primary)}`,
	`.${C.versions}{margin:8px 0 0;padding:4px;border-radius:12px;background:var(--k-tile,#fff);box-shadow:0 0 0 1px var(--k-line,rgba(10,10,10,.1))}`,
	`.${C.version}{display:flex;align-items:baseline;width:100%;margin:0;padding:8px 12px;box-sizing:border-box;border:0;border-radius:8px;background:transparent;color:var(--rr-text-primary);font-family:inherit;font-size:13px;font-weight:600;text-align:left;cursor:pointer;outline:none}`,
	`.${C.version}:hover{background:var(--k-soft,rgba(10,10,10,.05))}`,
	`.${C.version}>span{margin-left:8px;font-size:12px;font-weight:400;color:var(--rr-text-secondary)}`,
	`.${C.version}>span.is-current{margin-left:auto;font-weight:600}`,
	`.${C.versions}>p{margin:0;padding:8px 12px;font-size:12px;color:var(--rr-text-secondary)}`,
	'@media (max-width:600px){' +
		[
			`.${C.wrap}{align-items:flex-end;justify-content:stretch}`,
			`.${C.sheet}{width:100%;max-width:none;max-height:88%;border-radius:20px 20px 0 0;-webkit-transform:translateY(40px);transform:translateY(40px)}`,
			`.${C.grab}{display:block;flex:none;width:36px;height:4px;margin:8px auto -4px;border-radius:2px;background:var(--k-line-2,rgba(10,10,10,.2))}`,
			`.${C.body}{padding:24px 16px calc(24px + env(safe-area-inset-bottom))}`,
			`.${C.x}:after{content:'';position:absolute;top:-8px;right:-8px;bottom:-8px;left:-8px}`,
		].join('') +
		'}',
	`@media (prefers-reduced-motion:reduce){.${C.sheet}{-webkit-transform:none;transform:none;transition:opacity .15s}}`,
].join('');

/** Inject the sheet's stylesheet once per document. */
export function injectSheetStyles(): void {
	if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
	if (document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link TileInfo}. */
export interface TileInfoProps {
	/** The app. */
	app: DesktopApp;
	/** Its icon's image, if any. */
	icon?: string;
	/** Its icon's tone. */
	tone: TileIconTone;
	/** Its icon is dimmed (its plan ended). */
	dim: boolean;
	/** The teams and the workspace that put it on the Desktop. */
	from: string[];
	/** Whether only the workspace put it there (a building icon, not people). */
	fromWorkspace: boolean;
	/** The main button: Open, Renew the plan, or the request control. */
	primary: React.ReactNode;
	/** Removes the tile. Absent: no Remove. */
	onRemove?: () => void;
	/** The server adapter, for the version list. */
	adapter: DesktopAdapter;
	/** Opens the app (after a version is picked). Absent: a pick does not open it. */
	onLaunch?: () => void;
	/** Closes the sheet. */
	onClose: () => void;
}

/**
 * The Info sheet.
 *
 * @param props - See {@link TileInfoProps}.
 * @returns The sheet, drawn into the page body.
 */
export function TileInfo({ app, icon, tone, dim, from, fromWorkspace, primary, onRemove, adapter, onLaunch, onClose }: TileInfoProps): React.ReactElement {
	injectSheetStyles();
	const sheetRef = useRef<HTMLDivElement>(null);
	const [shown, setShown] = useState(false);
	const onCloseRef = useRef(onClose);
	onCloseRef.current = onClose;

	// Open with a short rise; Escape closes; Tab stays inside; focus goes back where it was
	useEffect(() => {
		const before = document.activeElement as HTMLElement | null;
		const layer = acquireOverlayLayer(true);
		const raf = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(() => setShown(true)) : 0;
		if (!raf) setShown(true);
		sheetRef.current?.focus();
		const onKey = (e: KeyboardEvent): void => {
			if (!isTopOverlayLayer(layer) || !sheetRef.current) return;
			if (e.key === 'Escape') {
				e.stopPropagation();
				onCloseRef.current();
			} else if (e.key === 'Tab') trapFocus(e, sheetRef.current);
		};
		document.addEventListener('keydown', onKey);
		return () => {
			if (raf && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(raf);
			document.removeEventListener('keydown', onKey);
			releaseOverlayLayer(layer);
			if (before?.isConnected) before.focus();
		};
	}, []);

	// The version: switchable where the session can override it (never for an agent: it runs its host's bundle)
	const canSwitch = !isAgent(app) && typeof adapter.getVersionOverride === 'function' && typeof adapter.applyVersionOverride === 'function';
	const [overrideSeq, setOverrideSeq] = useState(0);
	const override = useMemo<DesktopVersionOverride | null>(
		() => (canSwitch ? adapter.getVersionOverride!(app.id) : null),
		// eslint-disable-next-line react-hooks/exhaustive-deps -- overrideSeq forces the re-read after a pick
		[app.id, overrideSeq],
	);
	const devServed = !!app.dev && !override;
	const version = devServed ? 'dev' : override ? `${override.appVersion ? `${override.appVersion} ` : ''}v${override.version}` : (app.version ?? '');
	const [versionsOpen, setVersionsOpen] = useState(false);
	const [rows, setRows] = useState<DesktopVersionRow[] | null>(null);
	const [versionError, setVersionError] = useState<string | null>(null);

	/** Shows or hides the versions; they load on first open. */
	const toggleVersions = async (): Promise<void> => {
		setVersionsOpen((v) => !v);
		setVersionError(null);
		if (rows !== null) return;
		try {
			setRows(adapter.listVersions ? await adapter.listVersions(app.id) : []);
		} catch {
			setRows([]);
		}
	};

	/**
	 * Runs one version for this session (or, with null, goes back to the default).
	 *
	 * @param row - The version, or null for the default.
	 */
	const pick = (row: DesktopVersionRow | null): void => {
		let result: string | void;
		try {
			result = adapter.applyVersionOverride!(app.id, app.moduleId, row ? { version: row.registryVersion, appVersion: row.appVersion } : null);
		} catch (err) {
			setVersionError(err instanceof Error ? err.message : 'Could not switch version');
			return;
		}
		setVersionsOpen(false);
		setOverrideSeq((n) => n + 1);
		// A loaded app cannot be repointed: only a fresh start picks the version up
		if (result === 'reload-required') {
			window.location.reload();
			return;
		}
		if (row && onLaunch) onLaunch();
	};

	const what = isAgent(app) ? AGENT_LABEL : 'App';
	const ProvIcon = fromWorkspace ? Building2 : Users;

	return createPortal(
		<div className={shown ? `${C.wrap} ${C.open}` : C.wrap}>
			<div className={C.scrim} onClick={onClose} />
			<div ref={sheetRef} className={C.sheet} role="dialog" aria-modal="true" aria-label={`About ${app.name}`} tabIndex={-1}>
				<div className={C.grab} aria-hidden="true" />
				<button type="button" className={C.x} aria-label="Close" onClick={onClose}>
					<X size={16} aria-hidden="true" />
				</button>
				<div className={C.body}>
					<div className={C.top}>
						<TileIcon size={56} src={icon} tone={tone} agent={isAgent(app)} dim={dim} />
						<div>
							<h2 className={C.h2}>{app.name}</h2>
						</div>
					</div>
					{app.description?.trim() && <p className={C.p}>{app.description}</p>}
					{from.length > 0 && (
						<p className={C.prov}>
							<ProvIcon size={16} aria-hidden="true" />
							<span>{`From ${listNames(from)}.`}</span>
						</p>
					)}
					<div className={C.actions}>
						{primary}
						{onRemove && (
							<button type="button" className={C.btn} onClick={onRemove}>
								<Trash2 size={14} aria-hidden="true" />
								Remove
							</button>
						)}
					</div>
					<p className={C.meta}>
						{what}
						{version && (
							<>
								{', version '}
								{canSwitch ? (
									<button type="button" className={C.link} aria-expanded={versionsOpen} title="Switch version" onClick={() => void toggleVersions()}>
										{version}
									</button>
								) : (
									version
								)}
							</>
						)}
					</p>
					{versionsOpen && (
						<div className={C.versions}>
							{versionError && <p>{versionError}</p>}
							{rows === null && <p>Loading versions…</p>}
							{rows !== null && rows.length === 0 && <p>No other versions available</p>}
							{rows?.map((row) => {
								const current = row.registryVersion === (override?.version ?? app.registryVersion);
								return (
									<button key={row.registryVersion} type="button" className={C.version} aria-pressed={current} onClick={() => pick(row)}>
										{`${row.appVersion ? `${row.appVersion} ` : ''}v${row.registryVersion}`}
										{row.handles.length > 0 && <span>{row.handles.join(' · ')}</span>}
										{current && <span className="is-current">Current</span>}
									</button>
								);
							})}
							{override && (
								<button type="button" className={C.version} onClick={() => pick(null)}>
									Back to the default
								</button>
							)}
							{rows !== null && rows.length > 0 && <p>For this session only: it clears when this tab closes.</p>}
						</div>
					)}
				</div>
			</div>
		</div>,
		document.body,
	);
}

/** The sheet's class names, for another sheet drawn the same way. */
export const SHEET = C;
/** The class of the sheet's buttons, for the main button a caller passes in. */
export const INFO_BUTTON = C.btn;
/** On a button: the ink look. */
export const INFO_BUTTON_INK = `${C.btn} ${C.ink}`;
