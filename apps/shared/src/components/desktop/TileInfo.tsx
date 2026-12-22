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
import { acquireOverlayLayer, isTopOverlayLayer, releaseOverlayLayer, trapFocus, AGENT_LABEL, isAgent, TileIcon, type TileIconTone, SHEET as C, injectSheetStyles } from 'shell';
import { listNames } from './tileFrom';
import type { DesktopAdapter, DesktopApp, DesktopVersionOverride, DesktopVersionRow } from './types';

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

/** The class of the sheet's buttons, for the main button a caller passes in. */
export const INFO_BUTTON = C.btn;
/** On a button: the ink look. */
export const INFO_BUTTON_INK = `${C.btn} ${C.ink}`;
