// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A plan's trial: the pure half of the PlanPanel's Trial field.
 *
 * A plan opts into a trial through its metadata key `trialDays`: 0 or absent
 * is no trial, and the longest is {@link MAX_TRIAL_DAYS} days. The field is
 * typed as text, so what was typed is brought into that range before it is
 * stored. No React, no DOM, so a node test covers it.
 */

// =============================================================================
// CONSTANTS
// =============================================================================

/** The longest trial a plan may offer, in days. */
export const MAX_TRIAL_DAYS = 30;

/** What a trial means for the customer, shown under the field. */
export const TRIAL_NOTES: readonly string[] = ['A card is required up front.', "The plan's monthly resources are granted for the trial.", 'One trial per customer.'];

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The trial length a typed value stands for: a whole number of days from 0
 * (no trial) to {@link MAX_TRIAL_DAYS}. Anything that is not a number is no
 * trial.
 *
 * @param value - What was typed, or the stored metadata value.
 * @returns The trial length in days.
 */
export function trialDaysOf(value: unknown): number {
	const days = typeof value === 'number' ? value : typeof value === 'string' && value.trim() !== '' ? Number(value) : 0;
	if (!Number.isFinite(days)) return 0;
	return Math.min(MAX_TRIAL_DAYS, Math.max(0, Math.floor(days)));
}
