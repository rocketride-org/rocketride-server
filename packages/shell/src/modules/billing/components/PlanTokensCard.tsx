// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * PlanTokensCard: the org's platform plan and token balance on the cloud
 * desktop.
 *
 * Every member sees the plan and the tokens. Choosing a plan, managing it
 * and buying tokens are an org admin's, so only an admin is given the
 * buttons: one big button for the choice to make, the other action as a
 * quiet link (`planActions`). A member gets nothing to press. The tokens
 * left show as a ring (`PlanRing`). Where the host lets it, anyone can
 * minimise the box to its ring and open it again; the choice is saved
 * (`usePlanBoxMinimised`). A server that sells no plans (open source) sends
 * no platformPlan with its sign-in reply, and the card draws nothing there.
 *
 * Two parts: `PlanTokensCardView` is props in, callbacks out (what the tests
 * draw), and `PlanTokensCard` reads the signed-in user and wires the shell's
 * events to the view.
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Button } from '../../../components/button/Button';
import { Card } from '../../../components/card/Card';
import { StatusBadge } from '../../../components/status-badge/StatusBadge';
import type { StatusVariant } from '../../../components/status-badge/StatusBadge';
import { ConnectionManager } from '../../../connection/connection';
import { useShellConnection } from '../../../connection/ConnectionContext';
import { Minus } from 'lucide-react';
import { useAuthUser } from '../../../hooks/useAuthUser';
import { formatCount, TOKEN_RESOURCE } from '../../account/components/billingReads';
import { alertWords, allowanceCaption, isMinimised, MINIMISED_BELOW, PLAN_ACTION_LABEL, PLAN_RING_MINIMISED, PLAN_RING_OPEN, planActions, planAlert, planName, planSummary, showPlanLabel } from '../planBox';
import type { PlanAction } from '../planBox';
import { usePlanBoxMinimised } from '../usePlanBoxMinimised';
import { holdsPlatformPlan, PLATFORM_APP_ID, PLATFORM_APP_NAME } from '../platform';
import type { PlatformPlan } from '../platform';
import type { CreditBalance } from '../types';
import type { CheckoutPlan } from '../../checkout';
import { purchaseTopupPack } from '../topupPurchase';
import { PlanRing } from './PlanRing';
import { TopUpModal } from './TopUpModal';

// =============================================================================
// TEXT
// =============================================================================

/** What the plan part says when the org holds no plan. */
export { NO_PLAN } from '../planBox';

/** What a paid plan is for, said to an admin of an org on the Free plan. */
export const NO_PLAN_SENTENCE = 'A paid plan adds tokens every month and unlocks the developer tools.';

/** The Settings section the Manage plan button opens: SettingsProvider's Billing entry. */
export const BILLING_SECTION_ID = 'account:billing';

/** The word and the badge colour for a held plan that is not plainly active. */
const STATUS_WORDS: Record<string, { word: string; variant: StatusVariant }> = {
	trialing: { word: 'Trial', variant: 'info' },
	past_due: { word: 'Payment past due', variant: 'warning' },
};

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** The box: narrow and tall; it takes the width of the column its host gives it. */
	box: {
		width: '100%',
	} as CSSProperties,

	/** The plan, the tokens and the buttons, one under the other. */
	row: {
		display: 'flex',
		flexDirection: 'column',
		alignItems: 'stretch',
		gap: 16,
	} as CSSProperties,

	/** The ring, then the plan's name and what the ring measures, then the minimise button. */
	top: {
		display: 'flex',
		alignItems: 'center',
	} as CSSProperties,

	/** The plan's name over the caption, beside the ring. */
	summary: {
		display: 'flex',
		flexDirection: 'column',
		flex: '1 1 auto',
		minWidth: 0,
		marginLeft: 16,
	} as CSSProperties,

	/** The caption under the plan's name. */
	caption: {
		marginTop: 4,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** The round minimise button at the box's top right. */
	minimise: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		alignSelf: 'flex-start',
		flexShrink: 0,
		width: 28,
		height: 28,
		marginLeft: 8,
		padding: 0,
		border: 'none',
		borderRadius: '50%',
		background: 'transparent',
		color: 'var(--rr-text-secondary)',
		cursor: 'pointer',
	} as CSSProperties,

	/** The alert, in words, when the org is low or out of tokens. */
	alertLine: {
		fontSize: 13,
		fontWeight: 700,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	/** The minimised box: only the ring, pressable, no card around it. */
	ringButton: {
		display: 'block',
		padding: 0,
		border: 'none',
		borderRadius: '50%',
		background: 'transparent',
		cursor: 'pointer',
	} as CSSProperties,

	/** The plan's name, with its badge beside it. */
	value: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		fontSize: 16,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	/** A sentence under the plan's value. */
	sentence: {
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** The big button with its link centred under it, at the foot of the box. */
	actions: {
		display: 'flex',
		flexDirection: 'column',
	} as CSSProperties,

	/** A link under the big button (a margin, not flexbox gap). */
	linkUnder: {
		marginTop: 4,
	} as CSSProperties,

	/** A quiet action: text only, no box. */
	link: {
		height: 32,
		padding: '0 8px',
		border: 'none',
		borderRadius: 8,
		background: 'transparent',
		fontFamily: 'inherit',
		fontSize: 13,
		fontWeight: 600,
		color: 'var(--rr-text-secondary)',
		cursor: 'pointer',
		alignSelf: 'center',
	} as CSSProperties,

	/** Quiet links side by side, when there is no big button. */
	quietRow: {
		display: 'flex',
		marginLeft: -8,
	} as CSSProperties,

	/** The space before each quiet link after the first in a row. */
	linkAfter: {
		marginLeft: 8,
	} as CSSProperties,
};

// =============================================================================
// READS
// =============================================================================

/**
 * The org's token balance: the net balance of the token resource.
 *
 * @param credits - The sign-in reply's credits, when it carries them.
 * @returns The balance; 0 when the reply carries none, below 0 when the org owes tokens.
 */
export function tokenBalance(credits: CreditBalance | null | undefined): number {
	return credits?.balances?.[TOKEN_RESOURCE] ?? 0;
}

/**
 * The org's token balance as the card shows it: a grouped whole number,
 * which is how the Billing panel writes a token count (`formatCount`).
 *
 * @param credits - The sign-in reply's credits, when it carries them.
 * @returns The balance text; '0' when the reply carries no token balance.
 */
export function tokenBalanceText(credits: CreditBalance | null | undefined): string {
	return formatCount(tokenBalance(credits));
}

// =============================================================================
// THE VIEW
// =============================================================================

/** Props for {@link PlanTokensCardView}. */
export interface PlanTokensCardViewProps {
	/** The org's platform plan from the sign-in reply. */
	plan: PlatformPlan;
	/** The org's token balance, raw; can be below 0 when it owes tokens. */
	tokens: number;
	/** True when the signed-in user is an admin of the org: only an admin is given the buttons. */
	isAdmin: boolean;
	/** Starts the checkout of a platform plan. */
	onChoosePlan: () => void;
	/** Opens the Billing settings, where a plan is managed. */
	onOpenBilling: () => void;
	/** Opens the token purchase dialog. */
	onBuyTokens: () => void;
	/** True to draw only the ring (default false). */
	minimised?: boolean;
	/** True to offer the minimise button (default false). */
	minimisable?: boolean;
	/** Saves the minimise choice: true minimises, false opens. */
	onMinimise?: (next: boolean) => void;
}

/** The default for a view that cannot be minimised. */
function noop(): void {}

/**
 * The plan and tokens card, drawn from props.
 *
 * @param props - The plan, the balance, whether to offer the actions, and the two actions.
 * @returns The card.
 */
export function PlanTokensCardView({ plan, tokens, isAdmin, onChoosePlan, onOpenBilling, onBuyTokens, minimised = false, minimisable = false, onMinimise = noop }: PlanTokensCardViewProps): React.ReactElement {
	const held = holdsPlatformPlan(plan);
	const status = held ? STATUS_WORDS[plan.status] : undefined;
	const allowance = plan.allowance?.tokens ?? null;
	const alert = planAlert(held, plan.status, tokens, allowance);
	const name = planName(plan);

	// Minimised: the ring alone, which opens the box again
	if (minimised) {
		return (
			<button
				type="button"
				data-rr-plan-ring=""
				aria-expanded={false}
				aria-label={showPlanLabel(name, tokens, allowance, alert)}
				title={planSummary(name, tokens, allowance, alert)}
				style={styles.ringButton}
				onClick={() => onMinimise(false)}
			>
				<PlanRing tokens={tokens} allowance={allowance} alert={alert} size={PLAN_RING_MINIMISED} />
			</button>
		);
	}

	const { big, links } = planActions(held, alert, isAdmin);
	const handlers: Record<PlanAction, () => void> = { choose: onChoosePlan, manage: onOpenBilling, tokens: onBuyTokens };
	return (
		<div style={styles.box} data-rr-plan-box="">
		<Card>
			<div style={styles.row}>
				<div style={styles.top}>
					<PlanRing tokens={tokens} allowance={allowance} alert={alert} size={PLAN_RING_OPEN} />
					<div style={styles.summary}>
						<span style={styles.value}>
							{name}
							{status && <StatusBadge variant={status.variant}>{status.word}</StatusBadge>}
						</span>
						<span style={styles.caption}>{allowanceCaption(held, plan.allowance)}</span>
					</div>
					{minimisable && (
						<button type="button" data-rr-plan-minimise="" style={styles.minimise} aria-label="Minimise plan" aria-expanded={true} onClick={() => onMinimise(true)}>
							<Minus size={16} />
						</button>
					)}
				</div>
				{(alert === 'low' || alert === 'out') && <span style={styles.alertLine}>{alertWords(alert)}</span>}
				{!held && isAdmin && <span style={styles.sentence}>{NO_PLAN_SENTENCE}</span>}
				{(big || links.length > 0) && (
					<div style={styles.actions}>
						{big && (
							<Button variant="primary" large fullWidth onClick={handlers[big]}>
								{PLAN_ACTION_LABEL[big]}
							</Button>
						)}
						{big ? (
							links.map((action) => (
								<button key={action} type="button" style={{ ...styles.link, ...styles.linkUnder }} onClick={handlers[action]}>
									{PLAN_ACTION_LABEL[action]}
								</button>
							))
						) : (
							<div style={styles.quietRow}>
								{links.map((action, index) => (
									<button key={action} type="button" style={index > 0 ? { ...styles.link, ...styles.linkAfter } : styles.link} onClick={handlers[action]}>
										{PLAN_ACTION_LABEL[action]}
									</button>
								))}
							</div>
						)}
					</div>
				)}
			</div>
		</Card>
		</div>
	);
}

// =============================================================================
// THE CARD
// =============================================================================

/**
 * Starts the checkout of a platform plan: the shell's checkout flow listens
 * for `shell:subscribe` and takes the app whose plans it offers.
 */
export function choosePlatformPlan(): void {
	ConnectionManager.getInstance().emit('shell:subscribe', { app: { id: PLATFORM_APP_ID, name: PLATFORM_APP_NAME } });
}

/** Opens Settings on its Billing section, where a plan is managed. */
export function openBillingSettings(): void {
	ConnectionManager.getInstance().emit('shell:openOverlay', { id: 'settings', section: BILLING_SECTION_ID });
}

/** Props for {@link PlanTokensCard}. */
export interface PlanTokensCardProps {
	/** True to let the person minimise the box to its ring (default false: always open). */
	minimisable?: boolean;
	/** The window's width in px, for the default when no minimise choice is saved (default 1280: open). */
	windowWidth?: number;
}

/**
 * The org's plan and tokens, for a desktop host to place above its apps.
 * Draws nothing when nobody is signed in or the server sells no plans.
 *
 * @param props - {@link PlanTokensCardProps}.
 * @returns The card, or null.
 */
export function PlanTokensCard({ minimisable = false, windowWidth = MINIMISED_BELOW }: PlanTokensCardProps = {}): React.ReactElement | null {
	const user = useAuthUser();
	const [minimisedPref, setMinimised] = usePlanBoxMinimised();
	const minimised = minimisable && isMinimised(minimisedPref, windowWidth);
	const { client: shellClient, isConnected } = useShellConnection();
	const client = isConnected ? shellClient : null;
	// The token packs on sale, loaded when the purchase dialog is asked for; null while it is closed
	const [packs, setPacks] = useState<CheckoutPlan[] | null>(null);
	const plan = user?.platformPlan;
	const orgId = user?.organization?.id ?? '';
	const held = holdsPlatformPlan(plan);

	// Minimising unmounts the button pressed and mounts the other one: focus
	// follows to the ring, or back to "Minimise plan", when the person did it
	const toggled = useRef(false);
	const onMinimise = useCallback(
		(next: boolean) => {
			toggled.current = true;
			setMinimised(next);
		},
		[setMinimised]
	);
	useEffect(() => {
		if (!toggled.current) return;
		toggled.current = false;
		const tick = setTimeout(() => document.querySelector<HTMLElement>(minimised ? '[data-rr-plan-ring]' : '[data-rr-plan-minimise]')?.focus(), 0);
		return () => clearTimeout(tick);
	}, [minimised]);

	/** Opens the token purchase dialog with the platform app's packs. */
	const buyTokens = useCallback(async () => {
		if (!client) return;
		try {
			setPacks((await client.billing.getProductPrices(PLATFORM_APP_ID)) as unknown as CheckoutPlan[]);
		} catch (err) {
			ConnectionManager.getInstance().emit('shell:statusMessage', { message: err instanceof Error && err.message ? err.message : 'The token packs could not be loaded.' });
		}
	}, [client]);

	/** Buys the chosen pack: by the card on file, or on Stripe's Checkout page when there is none. */
	const purchase = useCallback(
		async (pack: CheckoutPlan) => {
			if (!client || !orgId) throw new Error('Not connected');
			return purchaseTopupPack(client, orgId, pack.stripePriceId, held);
		},
		[client, orgId, held]
	);

	if (!user || !plan) return null;
	// The test the account pages use for an org admin (AccountView's isOrgAdmin)
	const isAdmin = user.organization?.permissions?.includes('org.admin') ?? false;
	const credits = (user as { credits?: CreditBalance }).credits;
	return (
		<>
			<PlanTokensCardView
				plan={plan}
				tokens={tokenBalance(credits)}
				isAdmin={isAdmin}
				onChoosePlan={choosePlatformPlan}
				onOpenBilling={openBillingSettings}
				onBuyTokens={buyTokens}
				minimised={minimised}
				minimisable={minimisable}
				onMinimise={onMinimise}
			/>
			{packs && <TopUpModal plans={packs} onPurchase={purchase} onClose={() => setPacks(null)} />}
		</>
	);
}
