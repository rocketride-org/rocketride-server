// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// USE NOW — a local clock for time-based cells
// =============================================================================

import { useEffect, useState } from 'react';

/**
 * The current Unix time in seconds, updated every `intervalMs`.
 *
 * Only re-renders the caller (elapsed and idle cells count from it); it never
 * asks the server for anything.
 *
 * @param intervalMs - How often the time moves on (ms).
 * @returns Unix time, seconds.
 */
export function useNow(intervalMs: number): number {
	const [now, setNow] = useState(() => Date.now() / 1000);
	useEffect(() => {
		const timer = setInterval(() => setNow(Date.now() / 1000), intervalMs);
		return () => clearInterval(timer);
	}, [intervalMs]);
	return now;
}
