// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * useUtcToday: the current UTC day for a billing card that stays open.
 *
 * A card that read the clock once, at mount, kept asking for the day it was
 * opened on: left open across midnight UTC (or a month's end) it asked for a
 * range that missed the new day. The day is read again whenever the card
 * refreshes, and at each UTC midnight in case no refresh comes.
 */

import { useEffect, useState } from 'react';
import { msUntilNextUtcDay, utcDay } from './billingReads';

// =============================================================================
// HOOK
// =============================================================================

/**
 * The current UTC day, kept current while the card is mounted.
 *
 * @param refreshKey - Changes whenever the card refreshes; the clock is read again then.
 * @returns `YYYY-MM-DD`.
 */
export function useUtcToday(refreshKey?: unknown): string {
	const [today, setToday] = useState(() => utcDay(new Date()));

	useEffect(() => {
		// A refresh reads the clock again; the same day changes nothing.
		setToday(utcDay(new Date()));
		// Midnight UTC reads it too. A new day re-runs this effect, which arms
		// the timer for the midnight after.
		const timer = setTimeout(() => setToday(utcDay(new Date())), msUntilNextUtcDay(new Date()));
		return () => clearTimeout(timer);
	}, [refreshKey, today]);

	return today;
}
