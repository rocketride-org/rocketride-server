// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// BILLING CARDS: the plan, the tokens and the invoices, in the Settings look
// =============================================================================
//
// The top of Settings > Billing: a Plan card (its name, one line about it,
// Choose a plan or Change plan for an admin), a Tokens card (a meter, what is
// left and when more comes, Buy tokens for an admin), and the invoices of a
// held plan for an admin. The words come from the sign-in reply's
// platformPlan and the token balance, the same reads as the plan box on the
// Desktop, so the two always agree. What was used is the ledger's own usage
// since the period began, never the allowance less the balance: bought and
// carried-over tokens are in the balance too. Only an admin may read it.
// =============================================================================

import React, { useEffect, useState } from 'react';
import { planName } from '../../billing/planBox';
import { holdsPlatformPlan, type PlatformPlan } from '../../billing/platform';
import { addDays, formatCount, utcDay, type HistoryItem, type IBillingReads } from './billingReads';
import { useBillingRead } from './useBillingRead';
import { parseWireDate } from './shared';
import { Button } from '../../../components/button/Button';
import { Card } from '../../../components/card/Card';
import { CardTitle } from '../../../components/settings/SettingsParts';

/** How many invoices the card lists. */
const INVOICES_SHOWN = 6;

/** How many history lines the invoices card reads per page while it looks for payments. */
const HISTORY_PAGE = 50;

/** Month names, for "Resets on 1 January" and an invoice's month. */
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

// =============================================================================
// WORDS
// =============================================================================

/**
 * The line under the plan's name.
 *
 * @param held - Whether the workspace holds a paid plan.
 * @param admin - Whether the reader manages billing.
 * @param workspace - The workspace's name.
 * @param status - The subscription's status.
 * @returns The line.
 */
export function planLine(held: boolean, admin: boolean, workspace: string, status: string): string {
	const base = held
		? admin
			? `Billed to ${workspace || 'your workspace'}.`
			: `Paid by ${workspace || 'your workspace'}. Your workspace admins manage billing.`
		: admin
			? 'For one person trying things out.'
			: 'Your workspace is on the Free plan. Ask your workspace to choose a plan for more tokens.';
	const extra = status === 'trialing' ? ' Trial.' : status === 'past_due' ? ' Payment past due.' : '';
	return base + extra;
}

/**
 * When the next tokens come: the start of the next period.
 *
 * @param plan - The platform plan.
 * @returns E.g. "1 January", or '' when the period is not known.
 */
function nextPeriodDay(plan: PlatformPlan): string {
	const a = plan.allowance;
	if (!a?.periodStart) return '';
	// A zone-less wire datetime is UTC
	const start = parseWireDate(a.periodStart);
	if (Number.isNaN(start.getTime())) return '';
	const next = new Date(start.getTime());
	// The server's own period length (an annual plan's tokens come in 30-day blocks)
	next.setUTCDate(next.getUTCDate() + a.periodDays);
	return `${next.getUTCDate()} ${MONTHS[next.getUTCMonth()]}`;
}

/**
 * What the Tokens card says under its meter.
 *
 * @param plan - The platform plan.
 * @param tokens - The workspace's balance.
 * @param spent - The tokens used since the period began, or null when not known.
 * @returns Its parts: the left count, then the rest of the sentence.
 */
function tokensLine(plan: PlatformPlan, tokens: number, spent: number | null): { left: string; rest: string } {
	const left = formatCount(Math.max(0, tokens));
	const allowance = plan.allowance?.tokens ?? null;
	if (!allowance) return { left, rest: ' tokens left.' };
	const of = formatCount(allowance);
	// Past the allowance the rest came from other tokens (bought, carried over), so "of" would not hold
	const used = (when: string): string => (spent === null ? '' : spent > allowance ? ` ${formatCount(spent)} used${when}.` : ` ${formatCount(spent)} of ${of} used${when}.`);
	if (holdsPlatformPlan(plan)) {
		const when = nextPeriodDay(plan);
		return { left, rest: ` tokens left.${used(plan.allowance?.interval === 'year' ? ' this year' : ' this month')}${when ? ` Resets on ${when}.` : ''}` };
	}
	return { left, rest: ` tokens left.${used('')} The Free plan gives up to ${of} tokens every ${plan.allowance?.periodDays ?? 30} days.` };
}

/**
 * The tokens the workspace used since its allowance period began, from the usage ledger.
 *
 * @param plan - The platform plan, if one is shown.
 * @param reads - The billing reads, for an admin only (the server refuses the read to others).
 * @param refreshKey - Changes when the balance does; the usage is read again then.
 * @returns The tokens, or null while they are not known (no period on record, a failed read, not an admin).
 */
export function useTokensUsed(plan: PlatformPlan | undefined, reads: IBillingReads | undefined, refreshKey: unknown): number | null {
	// Read at each draw: every balance update draws the pane again, so the day needs no timer of its own
	const today = utcDay(new Date());
	const start = plan?.allowance?.periodStart ? parseWireDate(plan.allowance.periodStart) : null;
	const since = start && !Number.isNaN(start.getTime()) ? utcDay(start) : null;
	const { data, error } = useBillingRead(reads && since ? () => reads.usageDays(since, addDays(today, 1)).then((reply) => ({ since, tokens: reply.days.reduce((sum, day) => sum + day.tokens, 0) })) : null, [reads, since, today, refreshKey]);
	// The hook keeps its last answer when a later read fails or is no longer allowed: that one is not today's usage.
	// Nor does an answer for another period say anything about this one
	return reads && !error && data && data.since === since ? data.tokens : null;
}

// =============================================================================
// CARDS
// =============================================================================

/** Props for {@link PlanCard}. */
export interface IPlanCardProps {
	plan: PlatformPlan;
	admin: boolean;
	workspace: string;
	/** Choose a plan (none held) or change it. */
	onPlan?: (() => void) | undefined;
}

/**
 * The Plan card.
 *
 * @param props - See {@link IPlanCardProps}.
 * @returns The card.
 */
export const PlanCard: React.FC<IPlanCardProps> = ({ plan, admin, workspace, onPlan }) => {
	const held = holdsPlatformPlan(plan);
	return (
		<Card header={<CardTitle>Plan</CardTitle>}>
			<div className="rr-set-row">
				<div className="rr-set-row-main">
					<b>{planName(plan)}</b>
					<span>{planLine(held, admin, workspace, plan.status)}</span>
				</div>
				{admin && onPlan && <Button variant="secondary" onClick={onPlan}>{plan.status === 'past_due' ? 'Fix payment' : held ? 'Change plan' : 'Choose a plan'}</Button>}
			</div>
		</Card>
	);
};

/** Props for {@link TokensCard}. */
export interface ITokensCardProps {
	plan: PlatformPlan;
	/** The workspace's token balance. */
	tokens: number;
	/** The tokens used since the period began; null when not known (the meter and the sentence are left out). */
	spent: number | null;
	/** Opens the token purchase, for an admin where packs are on sale. */
	onBuy?: (() => void) | undefined;
}

/**
 * The Tokens card: a meter of what is used, then what is left.
 *
 * @param props - See {@link ITokensCardProps}.
 * @returns The card.
 */
export const TokensCard: React.FC<ITokensCardProps> = ({ plan, tokens, spent, onBuy }) => {
	const allowance = plan.allowance?.tokens ?? 0;
	const used = Math.min(allowance, spent ?? 0);
	const pct = allowance ? Math.min(100, Math.round((used / allowance) * 100)) : 0;
	const line = tokensLine(plan, tokens, spent);
	return (
		<Card header={<CardTitle>{holdsPlatformPlan(plan) && allowance ? 'Tokens this month' : 'Tokens'}</CardTitle>}>
			{allowance > 0 && spent !== null && (
				<div className="rr-set-meter" role="meter" aria-valuemin={0} aria-valuemax={allowance} aria-valuenow={used} aria-label="Tokens used">
					<i style={{ width: `${pct}%` }} />
				</div>
			)}
			<p className="rr-set-p">
				<b>{line.left}</b>
				{line.rest}
			</p>
			{onBuy && (
				<div className="rr-set-actions">
					<Button variant="secondary" onClick={onBuy}>Buy tokens</Button>
				</div>
			)}
		</Card>
	);
};

/**
 * An invoice's month and amount, from a payment line of the billing history.
 *
 * @param item - The line.
 * @returns The month ("November 2026") and the words under it ("$140.00, paid").
 */
function invoiceWords(item: HistoryItem): { month: string; sub: string } {
	// A zone-less wire datetime is UTC
	const d = item.date ? parseWireDate(item.date) : null;
	const month = d && !Number.isNaN(d.getTime()) ? `${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}` : item.description;
	const amount = item.amountCents != null ? `$${(item.amountCents / 100).toFixed(2)}` : '';
	return { month, sub: [amount, item.status ?? ''].filter(Boolean).join(', ') };
}

/** Props for {@link InvoicesCard}. */
export interface IInvoicesCardProps {
	reads: IBillingReads;
	/** Opens the payment portal, where each invoice is downloaded. */
	onOpenPortal: () => void;
}

/**
 * Invoices: the latest payments, each with Download (the payment portal).
 * Draws nothing until a payment is on record. The history mixes payments
 * with grants, usage and rollups, so the card reads page after page until it
 * has its payments or the history ends.
 *
 * @param props - See {@link IInvoicesCardProps}.
 * @returns The card, or null.
 */
export const InvoicesCard: React.FC<IInvoicesCardProps> = ({ reads, onOpenPortal }) => {
	const [items, setItems] = useState<HistoryItem[]>([]);
	useEffect(() => {
		let alive = true;
		/** Reads history pages, newest first, until enough payments are found or the history ends. */
		const load = async (): Promise<void> => {
			const found: HistoryItem[] = [];
			let cursor: string | undefined;
			do {
				const page = await reads.history(cursor, HISTORY_PAGE);
				if (!alive) return;
				found.push(...page.items.filter((i) => i.kind === 'payment'));
				setItems(found.slice(0, INVOICES_SHOWN));
				cursor = page.next ?? undefined;
			} while (cursor && found.length < INVOICES_SHOWN);
		};
		load().catch(() => undefined);
		return () => {
			alive = false;
		};
	}, [reads]);
	if (!items.length) return null;
	return (
		<Card header={<CardTitle>Invoices</CardTitle>}>
			{items.map((item, i) => {
				const w = invoiceWords(item);
				return (
					<div key={`${item.date ?? ''}${i}`} className="rr-set-row">
						<div className="rr-set-row-main">
							<b>{w.month}</b>
							{w.sub && <span>{w.sub}</span>}
						</div>
						<Button variant="secondary" onClick={onOpenPortal}>Download</Button>
					</div>
				);
			})}
		</Card>
	);
};
