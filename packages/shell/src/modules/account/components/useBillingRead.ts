// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * useBillingRead: one on-demand billing read with its loading and error
 * state, shared by the Billing and Earnings cards.
 *
 * A card re-reads when its inputs change (the day picked, the grouping, a
 * balance update), so two reads may be in flight at once: only the newest
 * may commit. The last good answer stays on screen while the next one loads,
 * and a failed read reports its message rather than an empty result.
 */

import { useEffect, useState } from 'react';
import type { DependencyList } from 'react';

// =============================================================================
// TYPES
// =============================================================================

/** What a card knows about its read. */
export interface IBillingReadState<T> {
	/** The last answer, or null before the first one. */
	data: T | null;
	/** Why the last read failed, or null when it answered. */
	error: string | null;
	/** True while a read is in flight. */
	loading: boolean;
}

// =============================================================================
// HOOK
// =============================================================================

/**
 * Runs a read whenever its inputs change and keeps only the newest answer.
 *
 * @param read - The read to run, or null to hold (nothing to ask yet).
 * @param deps - The inputs the read depends on.
 * @returns The answer, the error and the loading flag.
 */
export function useBillingRead<T>(read: (() => Promise<T>) | null, deps: DependencyList): IBillingReadState<T> {
	const [state, setState] = useState<IBillingReadState<T>>({ data: null, error: null, loading: read !== null });

	useEffect(() => {
		if (!read) {
			setState((prev) => ({ ...prev, loading: false }));
			return undefined;
		}
		// A later run of this effect retires this read before it lands.
		let current = true;
		setState((prev) => ({ ...prev, loading: true }));
		read().then(
			(data) => {
				if (current) setState({ data, error: null, loading: false });
			},
			(err: unknown) => {
				console.log('billing read failed:', err);
				if (current) setState((prev) => ({ data: prev.data, error: err instanceof Error && err.message ? err.message : String(err), loading: false }));
			}
		);
		return () => {
			current = false;
		};
		// The caller names the inputs; `read` itself is rebuilt every render.
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, deps);

	return state;
}
