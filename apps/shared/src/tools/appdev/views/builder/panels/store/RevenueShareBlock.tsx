// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// REVENUE SHARE BLOCK — the Store pane's read-only shares of net
// =============================================================================

/**
 * RevenueShareBlock — what the publisher receives, read-only.
 *
 * Shown in the Store pane of a pipeline (Package › Store) and of an app
 * (App Builder › Store). Two lines, read from the server's `shares` for the
 * published name: the publisher's share of the net value of the tokens
 * customers use, and of net subscription revenue. RocketRide sets both; the
 * pane cannot change them, so the block has no control.
 *
 * The block reads through the shell's connection. Until the name has shares
 * to read (no developer id yet, not connected, or the server has no answer),
 * it says so instead of showing a number. A read that fails says that, with
 * a Retry, rather than passing for a name with no shares.
 */

import React, { useEffect, useState, CSSProperties } from 'react';
import { Banner, Button, LabelValue, useShellConnection } from 'shell';
import { revenueShareLines } from './revenueShare';
import type { RevenueShares } from './revenueShare';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** The block: a form row of the Store card (label above its content). */
	block: {
		display: 'flex',
		flexDirection: 'column',
		gap: 4,
		marginBottom: 14,
		maxWidth: 560,
	} as CSSProperties,
	/** The block's label, as the pane's other form labels. */
	label: {
		fontSize: 11,
		fontWeight: 600,
		letterSpacing: '0.5px',
		textTransform: 'uppercase',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	/** The note under the lines. */
	help: {
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link RevenueShareBlock}. */
export interface IRevenueShareBlockProps {
	/** The published name, `developerId.name`; '' until the org has a developer id. */
	appId: string;
	/** "pipeline" or "app": what the note calls the thing. */
	noun: string;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the read-only "Revenue share" block.
 *
 * @param props - See {@link IRevenueShareBlockProps}.
 * @returns The block.
 */
export const RevenueShareBlock: React.FC<IRevenueShareBlockProps> = ({ appId, noun }) => {
	const { client, isConnected } = useShellConnection();
	// The answer for the name it was asked for; a name change drops the old answer.
	// `error` keeps a failed read apart from an answer with no shares.
	const [answer, setAnswer] = useState<{ appId: string; shares: RevenueShares | null; error: string | null } | null>(null);
	// Bumped by Retry, so the same name is asked again.
	const [attempt, setAttempt] = useState(0);

	useEffect(() => {
		if (!client || !isConnected || !appId) return undefined;
		// Only the newest request may commit.
		let current = true;
		client.billing
			.getShares(appId)
			.then((shares) => {
				if (current) setAnswer({ appId, shares, error: null });
			})
			.catch((err: unknown) => {
				console.log('revenue share read failed:', err);
				if (current) setAnswer({ appId, shares: null, error: err instanceof Error && err.message ? err.message : String(err) });
			});
		return () => {
			current = false;
		};
	}, [client, isConnected, appId, attempt]);

	const mine = answer && answer.appId === appId ? answer : null;
	const shares = mine?.shares ?? null;
	const failed = mine?.error ?? null;
	const settled = mine !== null;

	/** Asks again: the block shows Loading until the new answer lands. */
	const retry = (): void => {
		setAnswer(null);
		setAttempt((n) => n + 1);
	};

	return (
		<div style={styles.block}>
			<div style={styles.label}>Revenue share</div>
			{shares ? (
				<>
					{revenueShareLines(shares).map((line) => (
						<LabelValue key={line.label} label={line.label}>
							{line.text}
						</LabelValue>
					))}
					<div style={styles.help}>Set by RocketRide for this {noun}. You cannot change it here. Net is what customers pay, less the card fee, refunds and disputes; both shares are paid once a month, 30 days after the month ends.</div>
				</>
			) : failed ? (
				<>
					<Banner variant="error">The shares could not be read: {failed}</Banner>
					{/* A wrapper keeps the button its own width in the column. */}
					<div>
						<Button variant="secondary" small onClick={retry}>
							Retry
						</Button>
					</div>
				</>
			) : (
				<div style={styles.help}>{!appId ? `The shares show once your organization has a developer id and this ${noun} has a published name.` : settled ? `No shares to show yet. They are set by RocketRide when this ${noun} is listed.` : isConnected ? 'Loading…' : 'Connect to a server to see the shares.'}</div>
			)}
		</div>
	);
};
