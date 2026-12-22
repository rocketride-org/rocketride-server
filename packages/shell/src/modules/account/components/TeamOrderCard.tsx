// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * TeamOrderCard: the member's team order in the active organization (B39).
 * Drag or use the arrows to reorder; row one is the home team, and the
 * order is the `@team` resolution order. Drawn by the tabbed account view.
 */

import React, { useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { ChevronDown, ChevronUp, GripVertical } from 'lucide-react';
import { commonStyles } from '../../../themes/styles';
import { Card } from '../../../components/card/Card';
import { Banner } from '../../../components/banner/Banner';
import { Button } from '../../../components/button/Button';
import { StatusBadge } from '../../../components/status-badge/StatusBadge';
import type { TeamInfo } from '../types';
import { Avatar } from './shared';
import { moveItem, orderTeams, ordinal, pushRetiresSave } from './teamOrder';
import type { PendingSave } from './teamOrder';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** Vertical flex container that stacks row items without gaps. */
	rowList: { display: 'flex', flexDirection: 'column' } as CSSProperties,
	/** A single data row with horizontal layout, gap, padding, and a bottom border. */
	rowItem: { display: 'flex', alignItems: 'center', gap: 11, padding: '11px 18px', borderBottom: '1px solid var(--rr-border)', transition: 'background 0.1s' } as CSSProperties,
	/** Flex-growing info column inside a row item. */
	rowInfo: { flex: 1, minWidth: 0 } as CSSProperties,
	/** Primary text label within a row item. */
	rowName: { fontSize: 12, fontWeight: 500, color: 'var(--rr-text-primary)', marginBottom: 2 } as CSSProperties,

	/** Muted hint beside the Teams card title ("drag to order ..."). */
	cardHint: {
		...commonStyles.textMuted,
		fontWeight: 400,
		marginLeft: 10,
	} as CSSProperties,

	/**
	 * One team row of the Teams card: grip + chip + name + position + marker.
	 * The home row (first) carries the alt surface; the row under a drag
	 * carries the info-colored top edge as the drop indicator.
	 *
	 * @param home     - Whether this is row one (the home team).
	 * @param over     - Whether a dragged row is hovering this row.
	 * @param ghost    - Whether this row is the one being dragged.
	 * @param grabbable - Whether the rows can be dragged (more than one team, no save in flight).
	 * @param last     - Whether this is the last row (no divider; the footer follows).
	 */
	teamOrderRow: (home: boolean, over: boolean, ghost: boolean, grabbable: boolean, last: boolean): CSSProperties => ({
		...styles.rowItem,
		gap: 12,
		paddingTop: 10,
		paddingBottom: 10,
		cursor: grabbable ? 'grab' : 'default',
		background: home ? 'var(--rr-bg-surface-alt)' : 'transparent',
		opacity: ghost ? 0.4 : 1,
		boxShadow: over ? 'inset 0 2px 0 0 var(--rr-color-info)' : 'none',
		borderBottom: last ? 'none' : styles.rowItem.borderBottom,
		userSelect: 'none',
	}),

	/** Keyboard reorder controls at the right of a team row (Move up / Move down). */
	moveButtons: {
		display: 'flex',
		gap: 2,
		flexShrink: 0,
	} as CSSProperties,

	/** Drag grip icon slot at the left of a team row (fixed width so rows align without it). */
	grip: {
		width: 14,
		display: 'flex',
		alignItems: 'center',
		color: 'var(--rr-text-disabled)',
		flexShrink: 0,
	} as CSSProperties,

	/** Ordinal position caption after the team name ("1st", "2nd", ...). */
	position: {
		...commonStyles.textMuted,
		marginLeft: 8,
	} as CSSProperties,

	/** Footer sentence of the Teams card: what the order decides. */
	teamOrderFoot: {
		...commonStyles.textMuted,
		padding: '10px 18px',
		background: 'var(--rr-ui-head-bg, var(--rr-bg-surface-alt))',
		borderTop: '1px solid var(--rr-ui-card-border, var(--rr-border))',
		lineHeight: 1.5,
	} as CSSProperties,

	/** Spacing wrapper for the Teams card's error Banner. */
	teamOrderError: {
		padding: '12px 18px 0',
	} as CSSProperties,
};

// =============================================================================
// TEAM ORDER
// =============================================================================

/** The sentence under the Teams card: what the order decides (B39, §3.2, §6.2, §8.3). */
const TEAM_ORDER_FOOT = 'When you call a pipeline or open an app, the first team in this order that has published it answers. The usage of a run counts under the team whose publication served it; your own unpublished runs count under your home team, the first in this order.';

/** Drag payload type for a Teams card row (scoped so a foreign drag is ignored). */
const TEAM_ORDER_DND_MIME = 'application/x-rocketride-team-order';

/** Props accepted by the TeamOrderCard component. */
export interface TeamOrderCardProps {
	/** The active organization's teams (the server lists them in team order). */
	teams: TeamInfo[];
	/** The member's team order; empty falls back to the listing order. */
	order: readonly string[];
	/**
	 * Persists a new order; rejects with the server's message. Without it the
	 * card is read-only: the order and the Home marker, no grips and no arrows.
	 */
	onSetTeamOrder?: (order: string[]) => Promise<void>;
}

/**
 * The TEAMS card (B39): one row per
 * team of the active organization, draggable to reorder. Row one is the HOME
 * team and carries the Home marker; every row shows its position. A drop
 * commits immediately through `onSetTeamOrder` — there is no staged state
 * and no separate development-team setting. While the server answers, the
 * card shows the dropped order; a refusal (for example a home team without
 * `task.control`) restores the server's order and banners the message.
 */
export const TeamOrderCard: React.FC<TeamOrderCardProps> = ({ teams, order, onSetTeamOrder }) => {
	const ordered = useMemo(() => orderTeams(teams, order), [teams, order]);
	// The order shown while a drop is in flight (null = the server's order).
	const [pending, setPending] = useState<TeamInfo[] | null>(null);
	// The row being dragged and the row it hovers, by team id.
	const [draggingId, setDraggingId] = useState<string | null>(null);
	const [overId, setOverId] = useState<string | null>(null);
	const [error, setError] = useState<string | null>(null);
	const rows = pending ?? ordered;
	// A host that passes no `onSetTeamOrder` gets the order to read only
	const editable = onSetTeamOrder != null && rows.length > 1;
	const canReorder = editable && pending == null;
	// The save in flight: the ids it sent and whether the call has resolved.
	const saveRef = useRef<PendingSave | null>(null);

	// The server's answer to a saved order arrives as a pushed `order`; see
	// pushRetiresSave for which pushes retire the in-flight rows. The provider
	// drops profile responses that a save superseded, so a push that follows
	// the resolved call is authoritative.
	useEffect(() => {
		const save = saveRef.current;
		if (!save) return;
		if (
			pushRetiresSave(
				ordered.map((t) => t.id),
				save
			)
		) {
			saveRef.current = null;
			setPending(null);
		}
	}, [ordered]);

	/**
	 * Moves the row at `from` to `to`, shows the new order at once, and
	 * persists it; drag-and-drop and the keyboard buttons both land here. A
	 * refusal restores the server's order and names the reason.
	 */
	const commitMove = async (from: number, to: number): Promise<void> => {
		if (!onSetTeamOrder || !canReorder || from < 0 || to < 0 || to >= rows.length || from === to) return;
		const next = moveItem(rows, from, to);
		const ids = next.map((t) => t.id);
		saveRef.current = { ids, resolved: false };
		setPending(next);
		setError(null);
		try {
			await onSetTeamOrder(ids);
			if (saveRef.current?.ids === ids) saveRef.current.resolved = true;
		} catch (err) {
			// A rejection of a save that a newer one has superseded says nothing
			// about the rows on screen: leave them and the newer save alone.
			if (saveRef.current?.ids !== ids) return;
			setError(err instanceof Error ? err.message : 'Could not save the team order');
			saveRef.current = null;
			setPending(null);
		}
	};

	/** Starts a row drag: records the team id in the transfer data and locally. */
	const handleDragStart = (e: React.DragEvent, teamId: string): void => {
		if (!canReorder) {
			e.preventDefault();
			return;
		}
		e.dataTransfer.setData(TEAM_ORDER_DND_MIME, teamId);
		e.dataTransfer.effectAllowed = 'move';
		setDraggingId(teamId);
		setError(null);
	};

	/** Marks the hovered row as the drop target (rows accept only our drag). */
	const handleDragOver = (e: React.DragEvent, teamId: string): void => {
		if (!draggingId || !e.dataTransfer.types.includes(TEAM_ORDER_DND_MIME)) return;
		e.preventDefault();
		e.dataTransfer.dropEffect = 'move';
		if (overId !== teamId) setOverId(teamId);
	};

	/** Clears the drag visuals (drop or cancel). */
	const handleDragEnd = (): void => {
		setDraggingId(null);
		setOverId(null);
	};

	/** Drops the dragged row on `teamId` and commits the move. */
	const handleDrop = (e: React.DragEvent, teamId: string): void => {
		e.preventDefault();
		const from = rows.findIndex((t) => t.id === draggingId);
		const to = rows.findIndex((t) => t.id === teamId);
		handleDragEnd();
		void commitMove(from, to);
	};

	return (
		<Card
			noBodyPadding
			header={
				<>
					Teams
					<span style={styles.cardHint}>{rows.length > 1 ? (editable ? 'drag or use the arrows to order · the first team is your home team' : 'the first team is your home team') : 'your home team'}</span>
				</>
			}
		>
			{error && (
				<div style={styles.teamOrderError}>
					<Banner variant="error">{error}</Banner>
				</div>
			)}
			<div style={styles.rowList} role="list" aria-label="Team order">
				{rows.map((t, i) => {
					const home = i === 0;
					const last = i === rows.length - 1;
					return (
						<div
							key={t.id}
							role="listitem"
							aria-label={`${t.name}, ${ordinal(i + 1)}${home ? ', home team' : ''}`}
							draggable={canReorder}
							onDragStart={(e) => handleDragStart(e, t.id)}
							onDragOver={(e) => handleDragOver(e, t.id)}
							onDragLeave={() => {
								if (overId === t.id) setOverId(null);
							}}
							onDrop={(e) => handleDrop(e, t.id)}
							onDragEnd={handleDragEnd}
							style={styles.teamOrderRow(home, overId === t.id && draggingId !== t.id, draggingId === t.id, canReorder, last)}
						>
							<span style={styles.grip} aria-hidden="true">
								{canReorder && <GripVertical size={14} />}
							</span>
							<Avatar name={t.name} size={20} square />
							<div style={styles.rowInfo}>
								<div style={styles.rowName}>
									{t.name}
									<span style={styles.position}>{ordinal(i + 1)}</span>
								</div>
							</div>
							{home && <StatusBadge variant="success">Home</StatusBadge>}
							{editable && (
								<div style={styles.moveButtons}>
									<Button variant="ghost" small disabled={!canReorder || i === 0} title={`Move ${t.name} up`} onClick={() => void commitMove(i, i - 1)}>
										<ChevronUp size={14} aria-hidden="true" />
									</Button>
									<Button variant="ghost" small disabled={!canReorder || last} title={`Move ${t.name} down`} onClick={() => void commitMove(i, i + 1)}>
										<ChevronDown size={14} aria-hidden="true" />
									</Button>
								</div>
							)}
						</div>
					);
				})}
			</div>
			<div style={styles.teamOrderFoot}>{TEAM_ORDER_FOOT}</div>
		</Card>
	);
};
