// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// NOT ON YOUR DESKTOP: team and workspace apps a search found outside the groups
// =============================================================================
//
// Under the tiles while a search is on: each app's icon, name and where it
// reaches the person from, then its one button. "Add to my Desktop" adds it;
// a paid app that does not reach the person yet gets the host's Request
// permission instead. Which button a row gets is worked out in
// findDesktop.ts.

import React, { useState } from 'react';
import { RequestButton } from '../requests/RequestButton';
import { showToast } from '../../components/toast/Toast';
import { sourceLine, type FindEntry, type OffDesktopRow } from './findDesktop';
import { TileIcon } from './TileIcon';
import { DESK_CONTENT_MAX } from './tileStyle';
import type { DesktopApp } from './types';

// =============================================================================
// STYLES
// =============================================================================

const STYLE_ID = 'rr-dk-find-off';

const C = {
	section: 'rr-dk-fo',
	head: 'rr-dk-fo-head',
	list: 'rr-dk-fo-list',
	row: 'rr-dk-fo-row',
	words: 'rr-dk-fo-words',
	name: 'rr-dk-fo-name',
	from: 'rr-dk-fo-from',
	add: 'rr-dk-fo-add',
} as const;

const CSS = [
	`.${C.section}{width:100%;max-width:${DESK_CONTENT_MAX}px;padding:0 8px;box-sizing:border-box;text-align:left;font-family:var(--rr-font-family);color:var(--rr-text-primary)}`,
	`.${C.head}{margin:0 0 8px;font-size:16px;font-weight:700;line-height:1.35;letter-spacing:-.2px}`,
	`.${C.list}{list-style:none;margin:0;padding:0}`,
	`.${C.row}{display:flex;align-items:center;min-height:56px;padding:8px 0;box-sizing:border-box;border-top:1px solid var(--k-line,rgba(10,10,10,.1))}`,
	`.${C.row}:first-child{border-top:0}`,
	`.${C.list} .${C.row}>*+*{margin-left:12px}`,
	`.${C.words}{display:flex;flex-direction:column;flex:1;min-width:0}`,
	`.${C.name},.${C.from}{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}`,
	`.${C.name}{font-size:13px;font-weight:600;line-height:1.5}`,
	`.${C.from}{font-size:12px;line-height:1.45;color:var(--rr-text-secondary)}`,
	// Under the list's class too, so a host's own button reset never takes the border
	`.${C.list} .${C.add}{flex:none;height:28px;margin:0;padding:0 10px;box-sizing:border-box;border:1px solid var(--k-line-2,rgba(10,10,10,.2));border-radius:8px;background:var(--k-tile,#fff);color:var(--rr-text-primary);font-family:inherit;font-size:13px;font-weight:600;line-height:1;white-space:nowrap;cursor:pointer;outline:none;transition:background-color .15s,transform .1s,opacity .15s}`,
	`.${C.add}:hover{background:var(--k-panel,#f6f5f1)}`,
	`.${C.add}:active{-webkit-transform:scale(.97);transform:scale(.97)}`,
	`.${C.add}[disabled]{opacity:.45;cursor:default;-webkit-transform:none;transform:none}`,
	`[data-rr-kbd] .${C.add}:focus{outline:2px solid var(--rr-border-focus,#0089b8);outline-offset:2px}`,
	`@media (max-width:600px){.${C.section}{padding:0}.${C.list} .${C.add}{height:40px}}`,
].join('');

/** Inject the list's stylesheet once per document. */
function injectFindOffStyles(): void {
	if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
	if (document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

// =============================================================================
// COMPONENTS
// =============================================================================

/** Props for {@link FindOffDesktop}. */
export interface IFindOffDesktopProps {
	/** The rows, from offDesktopRows. */
	rows: readonly OffDesktopRow[];
	/** The workspace's name, for "In <workspace>". */
	workspaceName?: string;
	/** The Desktop's icon override, passed through. */
	resolveIcon?: (app: DesktopApp) => string | undefined;
	/** Adds an app to the person's Desktop; absent (the host cannot add apps), a row offers no Add. */
	onAdd?: (appId: string) => Promise<void> | void;
}

/** Props for {@link AddButton}. */
interface IAddButtonProps {
	entry: FindEntry;
	onAdd: (appId: string) => Promise<void> | void;
}

/**
 * "Add to my Desktop": disabled while the add is on its way, and again
 * usable if it fails. The row goes away by itself once the app is on the
 * Desktop.
 *
 * @param props - {@link IAddButtonProps}.
 * @returns The button.
 */
function AddButton({ entry, onAdd }: IAddButtonProps): React.ReactElement {
	const [busy, setBusy] = useState(false);
	const add = () => {
		setBusy(true);
		new Promise<void>((resolve) => resolve(onAdd(entry.id))).catch((err) => {
			console.log(`[desktop] add ${entry.id} failed:`, err);
			showToast(`Couldn't add ${entry.name}. Try again.`);
			setBusy(false);
		});
	};
	return (
		<button type="button" className={C.add} disabled={busy} onClick={add} aria-label={`Add ${entry.name} to my Desktop`}>
			Add to my Desktop
		</button>
	);
}

/**
 * The "Not on your Desktop" list.
 *
 * @param props - {@link IFindOffDesktopProps}.
 * @returns The list, or null when no row is left to draw.
 */
export function FindOffDesktop({ rows, workspaceName, resolveIcon, onAdd }: IFindOffDesktopProps): React.ReactElement | null {
	injectFindOffStyles();
	if (rows.length === 0) return null;

	return (
		<section aria-labelledby="rr-dk-fo-head" className={C.section}>
			<h2 id="rr-dk-fo-head" className={C.head}>
				Not on your Desktop
			</h2>
			<ul role="list" className={C.list}>
				{rows.map((row) => {
					const { entry, action } = row;
					const icon = resolveIcon?.({ id: entry.id, moduleId: entry.moduleId ?? '', name: entry.name, icon: entry.icon }) ?? entry.icon;
					return (
						<li key={entry.id} className={C.row}>
							<TileIcon size={40} src={icon} tone={entry.public === false ? 'ink' : 'paper'} />
							<span className={C.words}>
								<span className={C.name}>{entry.name}</span>
								<span className={C.from}>{sourceLine(row, workspaceName)}</span>
							</span>
							{action !== 'add' ? <RequestButton entry={entry} /> : onAdd ? <AddButton entry={entry} onAdd={onAdd} /> : null}
						</li>
					);
				})}
			</ul>
		</section>
	);
}
