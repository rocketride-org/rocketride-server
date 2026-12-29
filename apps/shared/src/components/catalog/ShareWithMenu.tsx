// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SHARE WITH: the lists a Catalog entry can go to, then the share box
// =============================================================================
//
// "Share with..." on a Made here row and "Add for a team" on a listing open
// the same thing the Desktop's tile menu does: the lists the person may share
// with (the whole workspace for an admin, then their teams), a list that has
// it already ticked and off, and the shell's share box once one is picked.
// The share itself, its toast and the bell's refresh are the box's.

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Building2, Check, Users } from 'lucide-react';
import { AnchoredPopup, shareTargets } from 'shell';
import type { AppManifestEntry, ShareTarget } from 'shell';
import { ShareConfirm } from '../desktop/ShareConfirm';
import { isAgentEntry } from './agentEntry';
import { marksOf } from './listingFacts';
import { publisherOf, type ListingEntry } from './listingPublisher';
import { useCatalogStyles } from './catalogStyles';

// =============================================================================
// RULES
// =============================================================================

/**
 * Whether the workspace holds the entry's plan: a free entry, or a paid one
 * that is subscribed, in its trial or waiting on a retried card.
 *
 * @param e - The catalog entry.
 * @returns True when a team it is shared with can open it.
 */
export function planHeld(e: { mode?: string; appStatus?: string }): boolean {
	if (e.mode !== 'subscription' && e.mode !== 'paywall') return true;
	return e.appStatus === 'subscribed' || e.appStatus === 'trialing' || e.appStatus === 'past_due';
}

/**
 * Whether "Share with..." (or "Add for a team") shows for an entry: a
 * published app (agents have no team share), a plan the workspace holds, and
 * a list the person may share with.
 *
 * @param e - The catalog entry.
 * @param identity - The sign-in reply, if any.
 * @returns True when the share list can open.
 */
export function canShareEntry(e: AppManifestEntry, identity: unknown): boolean {
	if (!identity || isAgentEntry(e) || typeof (e as ListingEntry).registryVersion !== 'number') return false;
	return planHeld(e as ListingEntry) && shareTargets(identity as Parameters<typeof shareTargets>[0]).length > 0;
}

/**
 * Whether a list already has the entry, by the marks on the person's own
 * Desktop ('org' for the workspace, 'team:<id>' for a team).
 *
 * @param target - The list.
 * @param marks - The entry's marks.
 * @returns True when it has it.
 */
function hasIt(target: ShareTarget, marks: readonly string[]): boolean {
	return marks.indexOf(target.everyone ? 'org' : `team:${target.id}`) !== -1;
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link ShareWithMenu}. */
export interface IShareWithMenuProps {
	/** The entry to share. */
	app: AppManifestEntry;
	/** The button that opened it (the list sits under it). */
	anchor: HTMLElement;
	/** Opened from the keyboard: the first row takes focus. */
	byKey: boolean;
	/** The signed-in viewer. */
	identity: unknown;
	/** The entry's icon image, for the share box. */
	icon?: string;
	/** The icon's tone. */
	tone: 'ink' | 'paper';
	/** Closes the list and the box. */
	onClose: () => void;
}

/**
 * The share list, then the share box for the list picked. With one list that
 * lacks the entry, the box opens straight away.
 *
 * @param props - {@link IShareWithMenuProps}.
 */
export const ShareWithMenu: React.FC<IShareWithMenuProps> = ({ app, anchor, byKey, identity, icon, tone, onClose }) => {
	useCatalogStyles();
	const targets = useMemo(() => shareTargets(identity as Parameters<typeof shareTargets>[0]), [identity]);
	const marks = useMemo(() => marksOf(app.id, identity), [app.id, identity]);
	const open = targets.filter((t) => !hasIt(t, marks));
	const [picked, setPicked] = useState<ShareTarget | null>(() => (targets.length === 1 && open.length === 1 ? open[0] : null));
	const anchorRef = useRef<HTMLElement | null>(anchor);
	anchorRef.current = anchor;
	const listRef = useRef<HTMLDivElement | null>(null);

	// The list takes focus on its first row when opened from the keyboard, else the list itself
	useEffect(() => {
		if (picked) return;
		const id = window.setTimeout(() => {
			const first = listRef.current?.querySelector<HTMLButtonElement>('button:not([disabled])');
			if (byKey && first) first.focus();
			else listRef.current?.focus({ preventScroll: true });
		}, 0);
		return () => window.clearTimeout(id);
		// eslint-disable-next-line react-hooks/exhaustive-deps -- once, when the list opens
	}, []);

	/** Closes the list and puts the focus back on its button. */
	const closeList = (): void => {
		onClose();
		if (anchor.isConnected) anchor.focus();
	};

	/** Up and Down move along the rows; Escape and Tab close. */
	const onKeyDown = (e: React.KeyboardEvent<HTMLDivElement>): void => {
		if (e.key === 'Escape') {
			e.preventDefault();
			e.stopPropagation();
			closeList();
			return;
		}
		if (e.key === 'Tab') {
			onClose();
			return;
		}
		if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
		e.preventDefault();
		const rows = Array.prototype.slice.call(listRef.current?.querySelectorAll('button:not([disabled])') ?? []) as HTMLButtonElement[];
		if (rows.length === 0) return;
		const at = rows.indexOf(document.activeElement as HTMLButtonElement);
		const next = e.key === 'ArrowDown' ? (at + 1) % rows.length : (at <= 0 ? rows.length - 1 : at - 1);
		rows[next].focus();
	};

	if (picked) {
		const e = app as ListingEntry;
		return (
			<ShareConfirm
				app={{ id: app.id, name: app.name, icon, publisher: publisherOf(e)?.developerId, mode: e.mode, registryVersion: e.registryVersion }}
				tone={tone}
				target={picked}
				onDesktop={!!app.onDesktop}
				onClose={onClose}
			/>
		);
	}

	const label = `Share ${app.name} with`;
	return (
		<AnchoredPopup anchorRef={anchorRef} open onClose={onClose} align="end" gap={6}>
			<div ref={listRef} className="rr-dk-ct-pop" role="menu" aria-label={label} tabIndex={-1} onKeyDown={onKeyDown}>
				<div className="rr-dk-ct-pop-head" aria-hidden="true">{label}</div>
				{targets.map((target) => {
					const name = (
						<>
							{target.name}
							{target.isDefault && <em>{' (default)'}</em>}
						</>
					);
					return hasIt(target, marks) ? (
						<button key={target.id} type="button" role="menuitemcheckbox" aria-checked="true" disabled className="rr-dk-ct-pop-row">
							<Check size={15} aria-hidden="true" />
							<span>
								{name}
								<span className="rr-dk-ct-sr">, already has it</span>
							</span>
						</button>
					) : (
						<button key={target.id} type="button" role="menuitem" className="rr-dk-ct-pop-row" onClick={() => setPicked(target)}>
							{target.everyone ? <Building2 size={15} aria-hidden="true" /> : <Users size={15} aria-hidden="true" />}
							<span>{name}</span>
						</button>
					);
				})}
			</div>
		</AnchoredPopup>
	);
};
