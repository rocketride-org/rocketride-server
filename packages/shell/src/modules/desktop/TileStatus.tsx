// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TILE STATUS: the one line under a tile's name
// =============================================================================
//
// A tile shows at most one status, the first that applies: a paid plan that
// ended (or, once a member asked for it, "Requested"), then anything else the
// Desktop learns about the app. A status with something to do carries a dot,
// and its line is a quiet button that does it; the tile menu's first row is
// the same fix. Every tile keeps the line's height, empty or not, so a row
// never changes height when a status comes or goes.

import React from 'react';
import { TILE, TILE_IS } from './tileStyles';

/** A tile's status. */
export interface TileStatusLine {
	/** What kind of status it is: a plan that ended, or a newer version for a list the person may update. */
	kind: 'plan' | 'update';
	/** The line's words. */
	words: string;
	/** Whether there is something to do (a dot, and the line is a button). */
	act: boolean;
	/** The tile menu's first row for it ('' for none). */
	menu: string;
}

/**
 * The status of a paid app whose plan ended: an admin renews it; a member asks
 * the workspace for it, and once asked it reads "Requested" with nothing to do.
 *
 * @param lapsed - Whether the app waits on a subscription the workspace does not hold.
 * @param admin - Whether the person is an admin of the workspace.
 * @param canAsk - Whether the person may ask for it (the workspace takes requests).
 * @param asked - Whether they have asked already.
 * @param pastDue - Whether the plan is held but its payment failed (an admin fixes the payment).
 * @returns The status, or null when the plan has not ended.
 */
export function planStatus(lapsed: boolean, admin: boolean, canAsk: boolean, asked: boolean, pastDue = false): TileStatusLine | null {
	if (!lapsed) return null;
	const words = pastDue ? 'Payment past due' : 'Plan ended';
	if (admin) return { kind: 'plan', words, act: true, menu: pastDue ? 'Fix payment' : 'Renew the plan' };
	if (asked) return { kind: 'plan', words: 'Requested', act: false, menu: 'Requested' };
	if (canAsk) return { kind: 'plan', words, act: true, menu: 'Request permission' };
	return { kind: 'plan', words, act: false, menu: '' };
}

/**
 * The status of an app one of whose team or workspace lists is on an older
 * version, for someone who may update that list.
 *
 * @param to - The newest version.
 * @returns The status.
 */
export function updateStatus(to: number): TileStatusLine {
	return { kind: 'update', words: 'Update ready', act: true, menu: `Update to version ${to}` };
}

/** Props for {@link TileStatus}. */
export interface TileStatusProps {
	/** The app's name, for the button's label. */
	appName: string;
	/** The status, or null for an empty line. */
	status: TileStatusLine | null;
	/** Runs the fix. */
	onAct: () => void;
	/** The key the Desktop's glide knows the line by (absent: not keyed). */
	flipKey?: string;
}

/**
 * The status line.
 *
 * @param props - See {@link TileStatusProps}.
 * @returns The line (empty when there is no status).
 */
export function TileStatus({ appName, status, onAct, flipKey }: TileStatusProps): React.ReactElement {
	const flip = flipKey ? { 'data-flip-key': flipKey, 'data-flip-kind': 'mid' } : null;
	if (!status) return <span className={`${TILE.need} ${TILE_IS.empty}`} aria-hidden="true" {...flip} />;
	const words = (
		<span className={TILE.needIn}>
			<span className={TILE.needText}>{status.words}</span>
		</span>
	);
	if (!status.act)
		return (
			<span className={TILE.need} {...flip}>
				{words}
			</span>
		);
	return (
		<button
			{...flip}
			type="button"
			className={`${TILE.need} ${TILE_IS.act}`}
			aria-label={`${appName}: ${status.words}. ${status.menu}`}
			onClick={(e) => {
				e.stopPropagation();
				onAct();
			}}
		>
			{words}
		</button>
	);
}
