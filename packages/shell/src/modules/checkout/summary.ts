// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CHECKOUT SUMMARY - what a Catalog app's Subscribe and Renew sheets say
// =============================================================================
//
// A Catalog app with one plan is bought from a short summary before the card
// step: the price, the seats, the trial or the billing, who is billed, where
// it goes once paid and who sells it. Renew is the same sheet for a plan that
// ended, with no trial. Pure, so the words are tested without a page.

import { planTrialDays } from './trial';
import type { CheckoutPlan } from './types';

/** Month names, short. */
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** What the sheet reads. */
export interface CheckoutSummaryInput {
	/** The app's name. */
	appName: string;
	/** Its publisher's public name. */
	publisher: string;
	/** The plan bought. */
	plan: CheckoutPlan;
	/** The workspace billed. */
	workspace: string;
	/** The plan ended: this is a renewal (no trial). */
	renew: boolean;
	/** The team it goes to once paid (an admin approving a request). */
	team?: string;
	/** Today, for the trial's end. */
	now: Date;
}

/** One row of the summary. */
export interface CheckoutSummaryRow {
	/** The row's name. */
	label: string;
	/** What it says. */
	text: string;
}

/** The sheet's words. */
export interface CheckoutSummary {
	/** "Subscribe" or "Renew <app>". */
	title: string;
	/** "<app> by <publisher>". */
	by: string;
	/** Price, Seats (a plan for several), Trial or Billing, Billed to. */
	rows: CheckoutSummaryRow[];
	/** Where it goes once paid; none on a renewal. */
	scope: string | null;
	/** Who sells it, cancelling and price changes. */
	fine: string;
	/** The main button. */
	action: string;
	/** The toast once paid. */
	done: string;
}

/**
 * A plan's seat count, when it is a plan for several people.
 *
 * @param plan - The plan.
 * @returns The seats, or 1.
 */
function seatsOf(plan: CheckoutPlan): number {
	const raw = (plan.metadata as { seats?: unknown } | null | undefined)?.seats;
	const n = typeof raw === 'number' ? raw : typeof raw === 'string' ? Number(raw) : 1;
	return Number.isFinite(n) && n > 1 ? Math.floor(n) : 1;
}

/**
 * An amount in dollars, with cents only when there are some: "$12", "$9.50".
 *
 * @param cents - The amount in cents.
 * @returns The words.
 */
function money(cents: number): string {
	const d = cents / 100;
	return `$${d % 1 ? d.toFixed(2) : String(d)}`;
}

/**
 * The sheet's words for a Catalog app's plan.
 *
 * @param input - See {@link CheckoutSummaryInput}.
 * @returns The title, rows, lines and button.
 */
export function checkoutSummary(input: CheckoutSummaryInput): CheckoutSummary {
	const { appName, publisher, plan, workspace, renew, team, now } = input;
	const interval = plan.interval === 'year' ? 'year' : 'month';
	const seats = seatsOf(plan);
	const price = `${money(Math.round(plan.amountCents / seats))}${seats > 1 ? ' a seat' : ''} a ${interval}`;
	const trial = renew ? 0 : planTrialDays(plan);
	const then = interval === 'year' ? 'yearly' : 'monthly';

	const rows: CheckoutSummaryRow[] = [{ label: 'Price', text: `${price}. Plus tax where it applies.` }];
	if (seats > 1) rows.push({ label: 'Seats', text: `${seats} (${money(plan.amountCents)} a ${interval}). Each person who opens it uses one. When all are in use, the next person sees No seats left.` });
	if (trial > 0) {
		const end = new Date(now.getTime());
		end.setDate(end.getDate() + trial);
		rows.push({ label: 'Trial', text: `Free until ${end.getDate()} ${MONTHS[end.getMonth()]}. Your card is saved now and nothing is charged today.` });
	} else {
		rows.push({ label: 'Billing', text: renew ? `Billed today, then ${then}. No trial this time: one per workspace.` : `Billed today, then ${then}.` });
	}
	rows.push({ label: 'Billed to', text: workspace });

	return {
		title: renew ? `Renew ${appName}` : 'Subscribe',
		by: `${appName} by ${publisher}`,
		rows,
		scope: renew ? null : team ? `Then it goes on the Desktops of ${team}.` : 'Subscribing puts it on your Desktop. Share it with a team to put it on theirs.',
		fine: `Sold by RocketRide on behalf of ${publisher}. Cancel any time in Settings › Billing. It stays open to the end of the month paid for. If the price changes, you hear first and it applies at renewal.`,
		action: renew ? 'Renew' : trial > 0 ? 'Start the free trial' : 'Subscribe',
		done: renew ? `${appName} is renewed.` : `${appName} is on your Desktop.`,
	};
}
