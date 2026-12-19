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
 * buttons. A server that sells no plans (open source) sends no platformPlan
 * with its sign-in reply, and the card draws nothing there.
 *
 * Two parts: `PlanTokensCardView` is props in, callbacks out (what the tests
 * draw), and `PlanTokensCard` reads the signed-in user and wires the shell's
 * events to the view.
 */

import React, { useCallback, useState } from 'react';
import type { CSSProperties } from 'react';
import { Button } from '../../../components/button/Button';
import { Card } from '../../../components/card/Card';
import { StatusBadge } from '../../../components/status-badge/StatusBadge';
import type { StatusVariant } from '../../../components/status-badge/StatusBadge';
import { ConnectionManager } from '../../../connection/connection';
import { useShellConnection } from '../../../connection/ConnectionContext';
import { useAuthUser } from '../../../hooks/useAuthUser';
import { formatCount, TOKEN_RESOURCE } from '../../account/components/billingReads';
import { holdsPlatformPlan, PLATFORM_APP_ID, PLATFORM_APP_NAME } from '../platform';
import type { PlatformPlan } from '../platform';
import type { CreditBalance } from '../types';
import type { CheckoutPlan } from '../../checkout';
import { purchaseTopupPack } from '../topupPurchase';
import { TopUpModal } from './TopUpModal';

// =============================================================================
// TEXT
// =============================================================================

/** What the plan part says when the org holds no plan. */
export const NO_PLAN = 'No plan';

/** What a plan is for, said to an org that holds none. */
export const NO_PLAN_SENTENCE = 'Running uses tokens. A plan adds tokens every month and unlocks the developer tools.';

/** What a member, who cannot choose a plan, is told. */
export const ASK_ADMIN_SENTENCE = 'Ask an admin of your organization to choose a plan.';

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

	/** One part: its label over its value. */
	part: {
		display: 'flex',
		flexDirection: 'column',
		gap: 4,
		minWidth: 0,
	} as CSSProperties,

	/** The plan part: its sentence wraps within the box. */
	planPart: {} as CSSProperties,

	/** A part's label. */
	label: {
		fontSize: 11,
		fontWeight: 600,
		textTransform: 'uppercase',
		letterSpacing: '0.04em',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** A part's value, with its badge beside it. */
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

	/** The buttons, one under the other at the foot of the box. */
	actions: {
		display: 'flex',
		flexDirection: 'column',
		gap: 8,
	} as CSSProperties,
};

// =============================================================================
// READS
// =============================================================================

/**
 * The org's token balance as the card shows it: the net balance of the token
 * resource as a grouped whole number, which is how the Billing panel writes a
 * token count (`formatCount`).
 *
 * @param credits - The sign-in reply's credits, when it carries them.
 * @returns The balance text; '0' when the reply carries no token balance.
 */
export function tokenBalanceText(credits: CreditBalance | null | undefined): string {
	return formatCount(credits?.balances?.[TOKEN_RESOURCE] ?? 0);
}

// =============================================================================
// THE VIEW
// =============================================================================

/** Props for {@link PlanTokensCardView}. */
export interface PlanTokensCardViewProps {
	/** The org's platform plan from the sign-in reply. */
	plan: PlatformPlan;
	/** The token balance, already formatted. */
	balance: string;
	/** True when the signed-in user is an admin of the org: only an admin is given the buttons. */
	isAdmin: boolean;
	/** Starts the checkout of a platform plan. */
	onChoosePlan: () => void;
	/** Opens the Billing settings, where a plan is managed. */
	onOpenBilling: () => void;
	/** Opens the token purchase dialog. */
	onBuyTokens: () => void;
}

/**
 * The plan and tokens card, drawn from props.
 *
 * @param props - The plan, the balance, whether to offer the actions, and the two actions.
 * @returns The card.
 */
export function PlanTokensCardView({ plan, balance, isAdmin, onChoosePlan, onOpenBilling, onBuyTokens }: PlanTokensCardViewProps): React.ReactElement {
	const held = holdsPlatformPlan(plan);
	const status = held ? STATUS_WORDS[plan.status] : undefined;
	return (
		<div style={styles.box}>
		<Card>
			<div style={styles.row}>
				<div style={{ ...styles.part, ...styles.planPart }}>
					<span style={styles.label}>Plan</span>
					<span style={styles.value}>
						{held ? (plan.plan ?? PLATFORM_APP_NAME) : NO_PLAN}
						{status && <StatusBadge variant={status.variant}>{status.word}</StatusBadge>}
					</span>
					{!held && <span style={styles.sentence}>{NO_PLAN_SENTENCE}</span>}
					{!held && !isAdmin && <span style={styles.sentence}>{ASK_ADMIN_SENTENCE}</span>}
				</div>
				<div style={styles.part}>
					<span style={styles.label}>Tokens</span>
					<span style={styles.value}>{balance}</span>
				</div>
				{isAdmin && (
					<div style={styles.actions}>
						{held ? (
							<Button variant="secondary" onClick={onOpenBilling}>
								Manage plan
							</Button>
						) : (
							<Button variant="primary" onClick={onChoosePlan}>
								Choose a plan
							</Button>
						)}
						<Button variant="secondary" onClick={onBuyTokens}>
							Buy tokens
						</Button>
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

/**
 * The org's plan and tokens, for a desktop host to place above its apps.
 * Draws nothing when nobody is signed in or the server sells no plans.
 *
 * @returns The card, or null.
 */
export function PlanTokensCard(): React.ReactElement | null {
	const user = useAuthUser();
	const { client: shellClient, isConnected } = useShellConnection();
	const client = isConnected ? shellClient : null;
	// The token packs on sale, loaded when the purchase dialog is asked for; null while it is closed
	const [packs, setPacks] = useState<CheckoutPlan[] | null>(null);
	const plan = user?.platformPlan;
	const orgId = user?.organization?.id ?? '';
	const held = holdsPlatformPlan(plan);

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
			<PlanTokensCardView plan={plan} balance={tokenBalanceText(credits)} isAdmin={isAdmin} onChoosePlan={choosePlatformPlan} onOpenBilling={openBillingSettings} onBuyTokens={buyTokens} />
			{packs && <TopUpModal plans={packs} onPurchase={purchase} onClose={() => setPacks(null)} />}
		</>
	);
}
