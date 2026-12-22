// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ShareConfirm: the box that asks before an app goes to a team or the whole
 * workspace. Its icon and "Share <app> with <team>?", then who gets it, the
 * version, who pays and what it needs (shareBox.ts words it), and Cancel and
 * Share. With `update` it moves a team to a newer version instead: one
 * Version line and Update.
 *
 * Share points the list at the version (`publishApp`); a toast says how it
 * went. Centred on a computer, a bottom sheet on a phone (the Info sheet's
 * look). Escape, the X, Cancel and the scrim close it; focus starts on the
 * main button, stays inside, and goes back where it was when it closes.
 */

import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { CreditCard, Plug, RefreshCw, Tag, Users, X } from 'lucide-react';
import { acquireOverlayLayer, isTopOverlayLayer, releaseOverlayLayer, trapFocus } from '../../components/modal/Modal';
import { showToast } from '../../components/toast/Toast';
import { ConnectionManager } from '../../connection/connection';
import { useAuthUser } from '../../hooks/useAuthUser';
import { useSubscriptions } from '../../hooks/useSubscriptions';
import { useViewportSize } from '../../hooks/useViewportSize';
import { newestVersion, shareKind, shareLines, type ShareBoxRow } from './shareBox';
import type { ShareTarget } from './teamShare';
import { TileIcon, type TileIconTone } from './TileIcon';
import { SHEET, injectSheetStyles } from './TileInfo';

// =============================================================================
// STYLES
// =============================================================================

const STYLE_ID = 'rr-dk-share';

const C = {
	list: 'rr-dk-sc-list',
	ic: 'rr-dk-sc-ic',
	main: 'rr-dk-sc-main',
	by: 'rr-dk-sc-by',
	link: 'rr-dk-sc-link',
	actions: 'rr-dk-sc-actions',
	stack: 'is-stack',
	btn: 'rr-dk-sc-btn',
	ink: 'is-ink',
} as const;

const CSS = [
	`.${C.by}{margin:0;font-size:13px;line-height:1.5;color:var(--rr-text-secondary)}`,
	`.${C.list}{list-style:none;margin:16px 0 4px;padding:0}`,
	`.${C.list}>li{display:flex;align-items:flex-start}`,
	`.${C.list}>li+li{margin-top:12px}`,
	`.${C.ic}{flex:none;display:flex;align-items:center;justify-content:center;width:28px;height:28px;margin-right:12px;border-radius:8px;background:var(--k-soft,rgba(10,10,10,.05));color:var(--rr-text-primary)}`,
	`.${C.main}{display:flex;flex-direction:column;min-width:0;font-size:13px;line-height:1.4}`,
	`.${C.main}>b{margin-bottom:2px;font-size:12px;font-weight:600;color:var(--rr-text-secondary)}`,
	`.${C.link}{display:inline;margin:0;padding:0 0 2px;border:0;border-bottom:1px solid currentColor;background:transparent;color:var(--rr-text-primary);font:inherit;font-weight:600;text-align:left;cursor:pointer;outline:none}`,
	`.${C.actions}{display:flex;justify-content:flex-end;margin-top:24px}`,
	`.${C.actions}>.${C.btn}+.${C.btn}{margin-left:8px}`,
	`.${C.actions}.${C.stack}{flex-direction:column;margin-top:16px}`,
	`.${C.actions}.${C.stack}>.${C.btn}+.${C.btn}{margin-left:0;margin-top:8px}`,
	`.${C.btn}{display:block;min-width:0;max-width:100%;height:32px;margin:0;padding:0 12px;box-sizing:border-box;border:1px solid var(--k-line-2,rgba(10,10,10,.2));border-radius:8px;background:var(--k-tile,#fff);color:var(--rr-text-primary);font-family:inherit;font-size:13px;font-weight:600;line-height:30px;text-align:center;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer;outline:none;transition:background-color .15s,transform .1s,opacity .15s}`,
	`.${C.btn}:hover{background:var(--k-panel,#f6f5f1)}`,
	`.${C.btn}:active{-webkit-transform:scale(.97);transform:scale(.97)}`,
	`.${C.btn}[disabled]{opacity:.45;cursor:default;-webkit-transform:none;transform:none}`,
	`.${C.btn}.${C.ink}{border-color:var(--k-ink,#0a0a0a);background:var(--k-ink,#0a0a0a);color:var(--k-on-ink,#f0efe9)}`,
	`.${C.btn}.${C.ink}:hover{opacity:.88}`,
	`.${C.stack} .${C.btn}{width:100%;height:40px;line-height:38px}`,
	`[data-rr-kbd] .${C.btn}:focus,[data-rr-kbd] .${C.link}:focus{outline:2px solid var(--rr-border-focus,#0089b8);outline-offset:2px}`,
].join('');

/** Inject the box's own stylesheet once per document. */
function injectShareStyles(): void {
	injectSheetStyles();
	if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
	if (document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

/** The icon of each line. */
const ROW_ICON: Record<ShareBoxRow['icon'], React.ReactElement> = {
	users: <Users size={15} aria-hidden="true" />,
	refresh: <RefreshCw size={15} aria-hidden="true" />,
	tag: <Tag size={15} aria-hidden="true" />,
	card: <CreditCard size={15} aria-hidden="true" />,
	plug: <Plug size={15} aria-hidden="true" />,
};

// =============================================================================
// WHERE AN APP IS SHARED
// =============================================================================

/** Which lists have an app now, and the newest version a list can take. */
export interface ShareState {
	/** The version each list is on, by publish target (`=team/<id>`, `=org/<id>`). */
	versions: Record<string, number>;
	/** The newest version a list can be pointed at, or null. */
	newest: number | null;
}

/**
 * Reads where an app is shared (the lists the person can see) and its newest
 * version. Null when it cannot be read.
 *
 * @param appId - The app.
 * @param own - Whether it is the workspace's own app.
 * @returns The state, or null.
 */
export async function readShareState(appId: string, own: boolean): Promise<ShareState | null> {
	const client = ConnectionManager.getInstance().getClient();
	if (!client) return null;
	try {
		const [pins, rail] = await Promise.all([client.whereApp(appId), client.listDeployments(appId)]);
		const versions: Record<string, number> = {};
		for (const pin of pins) {
			if ((pin as { enabled?: boolean }).enabled === false || typeof pin.version !== 'number' || !pin.audience) continue;
			versions[pin.audience] = pin.version;
		}
		return { versions, newest: newestVersion(rail, own) };
	} catch (err) {
		console.log('[desktop] could not read where the app is shared:', err);
		return null;
	}
}

/**
 * The publisher of an app: the server's, else the first part of its id.
 *
 * @param app - The app.
 * @returns The developer id.
 */
export function publisherOf(app: { id: string; publisher?: string }): string {
	return app.publisher || app.id.slice(0, Math.max(0, app.id.indexOf('.')));
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link ShareConfirm}. */
export interface ShareConfirmProps {
	/** The app: its id, name and icon, and what the box reads (publisher, model, the version the person runs). */
	app: { id: string; name: string; icon?: string; publisher?: string; mode?: string; registryVersion?: number };
	/** Its icon's tone. */
	tone?: TileIconTone;
	/** The list it goes to. */
	target: ShareTarget;
	/** Moving the list to a newer version: the one it has and the one it gets. */
	update?: { was: number; to: number };
	/** The app is on the person's own Desktop. */
	onDesktop?: boolean;
	/** Closes the box. */
	onClose: () => void;
}

/**
 * The share confirm box.
 *
 * @param props - See {@link ShareConfirmProps}.
 * @returns The box, drawn into the page body.
 */
export function ShareConfirm({ app, tone = 'paper', target, update, onDesktop = false, onClose }: ShareConfirmProps): React.ReactElement {
	injectShareStyles();
	const identity = useAuthUser();
	const { getStatus } = useSubscriptions();
	const phone = useViewportSize().w <= 600;
	const org = identity?.organization;
	const workspace = org?.name || 'The workspace';
	const developerId = org?.developerId ?? null;
	const publisher = publisherOf(app);
	const own = shareKind({ name: app.name, publisher, mode: app.mode }, developerId) === 'own';

	const sheetRef = useRef<HTMLDivElement>(null);
	const yesRef = useRef<HTMLButtonElement>(null);
	const [shown, setShown] = useState(false);
	const onCloseRef = useRef(onClose);
	onCloseRef.current = onClose;

	// The version to share: the update's, else the one the person runs, else the newest there is
	const [version, setVersion] = useState<number | null>(update?.to ?? app.registryVersion ?? null);
	const [newest, setNewest] = useState<number | null | undefined>(update ? null : undefined);
	useEffect(() => {
		if (update) return;
		let alive = true;
		const client = ConnectionManager.getInstance().getClient();
		if (!client) return setNewest(null);
		client.listDeployments(app.id).then(
			(rail) => {
				if (!alive) return;
				const n = newestVersion(rail, own);
				setNewest(n);
				setVersion((v) => v ?? n);
			},
			(err) => {
				console.log('[desktop] could not read the versions:', err);
				if (alive) setNewest(null);
			},
		);
		return () => {
			alive = false;
		};
		// eslint-disable-next-line react-hooks/exhaustive-deps -- read once per box
	}, [app.id]);

	// Open with a short rise; Escape closes; Tab stays inside; focus goes back where it was
	useEffect(() => {
		const before = document.activeElement as HTMLElement | null;
		const layer = acquireOverlayLayer(true);
		const raf = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(() => setShown(true)) : 0;
		if (!raf) setShown(true);
		const yes = yesRef.current;
		if (yes && !yes.disabled) yes.focus();
		else sheetRef.current?.focus();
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

	const status = getStatus(app.id);
	const plan = status === 'subscribed' || status === 'trialing' ? { status } : null;
	const lines =
		version === null
			? null
			: shareLines({ app: { name: app.name, publisher, mode: app.mode }, target, workspace, developerId, version, using: app.registryVersion, was: update?.was, newer: newest, plan, onDesktop });
	const label = lines ? lines.title.slice(0, -1) : `Share ${app.name}`;
	const to = target.everyone ? `everyone in ${workspace}` : target.name;

	/** Points the list at the version, then says how it went. */
	const share = (): void => {
		if (!lines || version === null) return;
		onClose();
		const client = ConnectionManager.getInstance().getClient();
		const failed = update ? `Couldn't update ${app.name} for ${to}.` : `Couldn't share ${app.name} with ${to}.`;
		if (!client) return showToast(failed);
		client.publishApp(app.id, version, target.audience).then(
			() => {
				showToast(update ? `Updated ${app.name} for ${to} to version ${version}.` : `Shared ${app.name} with ${to}.`);
				// A share answers the open requests for it
				ConnectionManager.getInstance().emit('shell:requestsChanged', {});
			},
			(err) => {
				console.log('[desktop] share failed:', err);
				showToast(failed);
			},
		);
	};

	const yes = (
		<button key="yes" ref={yesRef} type="button" className={`${C.btn} ${C.ink}`} disabled={!lines} onClick={share}>
			{lines?.action ?? 'Share'}
		</button>
	);
	const no = (
		<button key="no" type="button" className={C.btn} onClick={onClose}>
			Cancel
		</button>
	);

	return createPortal(
		<div className={shown ? `${SHEET.wrap} ${SHEET.open}` : SHEET.wrap}>
			<div className={SHEET.scrim} onClick={onClose} />
			<div ref={sheetRef} className={SHEET.sheet} role="dialog" aria-modal="true" aria-label={label} tabIndex={-1}>
				<div className={SHEET.grab} aria-hidden="true" />
				<button type="button" className={SHEET.x} aria-label="Close" onClick={onClose}>
					<X size={16} aria-hidden="true" />
				</button>
				<div className={SHEET.body}>
					<div className={SHEET.top}>
						<TileIcon size={48} src={app.icon} tone={tone} />
						<div>
							<h2 className={SHEET.h2}>{lines ? lines.title : `Share ${app.name} with ${to}?`}</h2>
							{lines?.sub && <p className={C.by}>{lines.sub}</p>}
						</div>
					</div>
					{lines ? (
						<ul className={C.list}>
							{lines.rows.map((row) => (
								<li key={row.label + row.icon}>
									<span className={C.ic}>{ROW_ICON[row.icon]}</span>
									<span className={C.main}>
										<b>{row.label}</b>
										<span>{row.text}</span>
									</span>
								</li>
							))}
						</ul>
					) : (
						newest === null && <p className={C.by}>{`Couldn't find a version of ${app.name} to share.`}</p>
					)}
					{lines?.newer && (
						<p className={C.by}>
							<button type="button" className={C.link} onClick={() => setVersion(lines.newer)}>
								{`Version ${lines.newer} is newer. Share version ${lines.newer} instead`}
							</button>
						</p>
					)}
					<div className={phone ? `${C.actions} ${C.stack}` : C.actions}>{phone ? [yes, no] : [no, yes]}</div>
				</div>
			</div>
		</div>,
		document.body,
	);
}
