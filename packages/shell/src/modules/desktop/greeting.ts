// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// GREETING — the Desktop's plain welcome line
// =============================================================================

/**
 * The part of the day the greeting opens with.
 *
 * @param now - Current time, injectable for testing; defaults to new Date().
 * @returns "Good morning" before noon, "Good afternoon" before 6pm, else "Good evening".
 */
export function dayPart(now: Date = new Date()): string {
	const hour = now.getHours();
	return hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening';
}

/**
 * The plain greeting the Desktop shows: the part of the day, then the first
 * name when there is one. No variation, no punctuation at the end.
 *
 * @param firstName - User's first name; omitted, the greeting alone.
 * @param now - Current time, injectable for testing; defaults to new Date().
 * @returns For example "Good afternoon, Ada".
 */
export function plainGreeting(firstName?: string, now: Date = new Date()): string {
	const part = dayPart(now);
	return firstName ? `${part}, ${firstName}` : part;
}
