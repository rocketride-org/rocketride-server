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
 * left show as a ring (`PlanRing`). On the Desktop anyone can minimise the
 * box to its ring and open it again; the Desktop decides the fold
 * (desktop/usePlanBox.ts) and passes it to `PlanBox`. A server that sells no plans
 * (open source) sends no platformPlan with its sign-in reply, and the card
 * draws nothing there; nor while the server could not read the org's plan
 * (`shownPlan`).
 *
 * Three parts: `PlanTokensCardView` is props in, callbacks out (what the
 * tests draw), `usePlanState` reads the signed-in user and wires the shell's
 * events, and `PlanBox` draws the one with the other. The Builder sidebar's
 * plan card (sidebar-footer/PlanFoot.tsx) draws the same state smaller.
 * `PlanTokensCard` is the box a host places with no fold.
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ConnectionManager } from '../../../connection/connection';
import { useShellConnection } from '../../../connection/ConnectionContext';
import { Minus } from 'lucide-react';
import { useAuthUser } from '../../../hooks/useAuthUser';
import { formatCount } from '../../account/components/billingReads';
import { alertWords, allowanceCaption, PLAN_ACTION_LABEL, planActions, planAlert, planName, planSummary, ringPercent, tokensLeft } from '../planBox';
import type { PlanAction } from '../planBox';
import { holdsPlatformPlan, PLATFORM_APP_ID, PLATFORM_APP_NAME, shownPlan } from '../platform';
import type { PlatformPlan } from '../platform';
import type { CreditBalance } from '../types';
import type { CheckoutPlan } from '../../checkout';
import { purchaseTopupPack } from '../topupPurchase';
import { beginPlanCheckout, endPlanCheckout, usePlanCheckout } from '../planCheckout';
import { useLiveCredits } from '../useLiveCredits';
import { useTokenBalance } from '../useTokenBalance';
import { PlanRing } from './PlanRing';
import { injectPlanBoxStyles, PB } from './planBoxStyles';
import { settleProductPrices } from './billingLoad';
import { TopUpModal } from './TopUpModal';

// =============================================================================
// TEXT
// =============================================================================

/** What a paid plan is for, said to an admin of an org on the Free plan. */
export const NO_PLAN_SENTENCE = 'A paid plan adds tokens every month and unlocks the developer tools.';

/** The Settings section the Manage plan button opens: SettingsProvider's Billing entry. */
export const BILLING_SECTION_ID = 'account:billing';

/** The word and the badge's tone for a held plan that is not plainly active. */
export const STATUS_WORDS: Record<string, { word: string; tone: string }> = {
	trialing: { word: 'Trial', tone: PB.info },
	past_due: { word: alertWords('due'), tone: PB.warning },
};

/** The box's element id, which its fold button controls. */
const BOX_ID = 'rr-plan-box';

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
	/** True to fold the box to its ring (default false). */
	minimised?: boolean;
	/** True to offer the minimise button (default false). */
	minimisable?: boolean;
	/** Saves the minimise choice: true minimises, false opens. */
	onMinimise?: (next: boolean) => void;
	/** True to pop the "!" in (its first showing). */
	popAlert?: boolean;
	/** True to fold or open at once, without the morph (default false). */
	instant?: boolean;
	/** Tokens a purchase just added, said under the caption; null or absent for none. */
	added?: number | null;
	/** Takes the box's element, for its motion. */
	boxRef?: React.Ref<HTMLElement>;
	/** Takes the fold button. */
	foldRef?: React.Ref<HTMLButtonElement>;
}

/**
 * The plan and tokens box, drawn from props: one element that folds to its
 * ring. Open, the ring, the plan's name and what the ring measures, then the
 * alert, the sentence and the actions; folded, the ring alone, which is then
 * the button that opens it, with the plan in a tooltip.
 *
 * @param props - The plan, the balance, whether to offer the actions, and the actions.
 * @returns The box.
 */
export function PlanTokensCardView({ plan, tokens, isAdmin, onChoosePlan, onOpenBilling, onBuyTokens, minimised = false, minimisable = false, onMinimise, popAlert = false, instant = false, added = null, boxRef, foldRef }: PlanTokensCardViewProps): React.ReactElement {
	const held = holdsPlatformPlan(plan);
	const status = held ? STATUS_WORDS[plan.status] : undefined;
	const allowance = plan.allowance?.tokens ?? null;
	const alert = planAlert(held, plan.status, tokens, allowance);
	const name = planName(plan);
	const folded = minimisable && minimised;
	const { big, links } = planActions(held, alert, isAdmin);
	const handlers: Record<PlanAction, () => void> = { choose: onChoosePlan, manage: onOpenBilling, tokens: onBuyTokens };
	const lowLine = alert === 'low' || alert === 'out';
	const sentence = !held && isAdmin;
	const more = lowLine || sentence || !!big || links.length > 0;
	const classes = [PB.box, folded ? PB.folded : '', alert ? PB.alerted : '', instant ? PB.instant : ''].filter(Boolean).join(' ');
	const link = (action: PlanAction): React.ReactElement => (
		<button key={action} type="button" className={PB.link} onClick={handlers[action]}>
			{PLAN_ACTION_LABEL[action]}
		</button>
	);
	return (
		<aside ref={boxRef} id={BOX_ID} className={classes} aria-label="Plan and tokens" data-rr-plan-box="">
			<div className={PB.top}>
				<PlanRing tokens={tokens} allowance={allowance} alert={alert} pop={popAlert} />
				<div className={PB.id}>
					<div className={`${PB.fx} ${PB.full}`}>
						<div className={PB.clip}>
							<div className={PB.in}>
								<span className={PB.name}>{name}</span>
								{status && <span className={`${PB.badge} ${status.tone}`}>{status.word}</span>}
								<span className={PB.cap}>{allowanceCaption(plan.allowance)}</span>
								{added != null && <span className={PB.added} role="status">+{formatCount(added)} added</span>}
							</div>
						</div>
					</div>
				</div>
				{minimisable && (
					<button
						ref={foldRef}
						type="button"
						className={PB.fold}
						data-rr-plan-fold=""
						aria-controls={BOX_ID}
						aria-expanded={!folded}
						aria-label={folded ? `${planSummary(name, tokens, allowance, alert)} Show plan` : 'Minimise plan'}
						onClick={() => onMinimise?.(!folded)}
					>
						<Minus size={16} aria-hidden="true" />
					</button>
				)}
				{minimisable && (
					<span className={PB.tip} aria-hidden="true">
						<b>{name}</b>
						<span>{tokensLeft(tokens, allowance)}</span>
						{alert && <span className={PB.tipAlert}>{alertWords(alert)}</span>}
					</span>
				)}
			</div>
			{more && (
				<div className={`${PB.fx} ${PB.more}`}>
					<div className={PB.clip}>
						<div className={PB.in}>
							{lowLine && (
								<p className={PB.low}>
									<b>{alertWords(alert)}</b>
								</p>
							)}
							{sentence && <p className={PB.sentence}>{NO_PLAN_SENTENCE}</p>}
							{big ? (
								<div className={PB.actions}>
									<button type="button" className={PB.cta} onClick={handlers[big]}>
										{PLAN_ACTION_LABEL[big]}
									</button>
									{links.map(link)}
								</div>
							) : (
								links.length > 0 && <div className={`${PB.actions} ${PB.quiet}`}>{links.map(link)}</div>
							)}
						</div>
					</div>
				</div>
			)}
		</aside>
	);
}

// =============================================================================
// MOTION
// =============================================================================

// The ring's last sweep and the "!"s that have popped in. They outlive the box: the Desktop draws it anew when the
// box moves to another place and each time the person comes back from the Catalog, and neither shows again then

/** The balance whose ring swept in last, and when, so a redraw part way through picks the sweep up. */
let swept = { key: '', at: 0 };

/** The alerts whose "!" has popped in, per person and reason. */
const popped = new Set<string>();

/** How long the ring's arrival takes, in ms. */
const ARRIVE_MS = 700;

/** How long "+N added" stays in the box after a purchase, in ms. */
const ADDED_MS = 4000;

/** Whether the person asks for less motion. */
function reducedMotion(): boolean {
	return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * The ring's arrival: the arc sweeps from empty and the number counts up,
 * once per balance; a redraw part way through picks the sweep up where it was.
 *
 * @param box - The box.
 * @param key - The person and the balance.
 * @returns Stops the sweep.
 */
function arrive(box: HTMLElement, key: string): () => void {
	const ring = box.querySelector<HTMLElement>(`.${PB.ring}`);
	const arc = box.querySelector<SVGElement>(`.${PB.arc}`);
	const num = box.querySelector<HTMLElement>(`.${PB.n}`);
	if (!ring || !arc || !num || typeof requestAnimationFrame !== 'function') return () => {};
	const now = (): number => (typeof performance !== 'undefined' ? performance.now() : Date.now());
	if (swept.key !== key) swept = { key, at: now() };
	else if (now() - swept.at >= ARRIVE_MS) return () => {};
	if (reducedMotion()) return () => {};
	const left = Number(ring.dataset.left) || 0;
	const pct = Number(ring.dataset.pct) || 0;
	const t0 = swept.at;
	let frame = 0;
	const settle = (): void => {
		arc.style.transition = '';
		arc.style.strokeDashoffset = '';
		arc.style.opacity = '';
		num.textContent = formatCount(left);
	};
	const step = (): void => {
		const t = Math.min(1, (now() - t0) / ARRIVE_MS);
		const e = 1 - Math.pow(1 - t, 3);
		arc.style.strokeDashoffset = String(100 - pct * e);
		arc.style.opacity = pct * e > 0.5 || t === 1 ? '' : '0';
		num.textContent = formatCount(left * e);
		if (t < 1) frame = requestAnimationFrame(step);
		else settle();
	};
	arc.style.transition = 'none';
	step();
	return () => {
		cancelAnimationFrame(frame);
		settle();
	};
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

/** What the Desktop decides for the box it places: {@link PlanTokensCardView}'s fold. */
export interface PlanBoxProps {
	/** True to fold the box to its ring (default false). */
	minimised?: boolean;
	/** Saves the minimise choice; without it the box cannot be minimised. */
	onMinimise?: (next: boolean) => void;
	/** True to fold or open at once, without the morph (default false). */
	instant?: boolean;
	/** Takes the fold button. */
	foldRef?: React.Ref<HTMLButtonElement>;
}

/** The org's plan, its balance and what can be done about them, for a view to draw. */
export interface PlanState extends Pick<PlanTokensCardViewProps, 'plan' | 'tokens' | 'isAdmin' | 'onChoosePlan' | 'onOpenBilling' | 'onBuyTokens'> {
	/** Tokens a purchase just added, or null for none. */
	added: number | null;
	/** True while the purchase dialog or the checkout covers the view. */
	covered: boolean;
	/** The purchase dialog while it is open, drawn on the page; the view renders it beside itself. */
	dialog: React.ReactNode;
}

/**
 * The org's plan and tokens with their actions wired to the shell: what the
 * Desktop's box draws. Shell-internal, not on the api.ts surface.
 *
 * @returns The state, or null when nobody is signed in or the server sells no plans.
 */
export function usePlanState(): PlanState | null {
	const user = useAuthUser();
	const { client: shellClient, isConnected } = useShellConnection();
	const client = isConnected ? shellClient : null;
	// The token packs on sale, loaded when the purchase dialog is asked for; null while it is closed
	const [packs, setPacks] = useState<CheckoutPlan[] | null>(null);
	const plan = shownPlan(user?.platformPlan);
	const orgId = user?.organization?.id ?? '';
	const held = holdsPlatformPlan(plan);
	// The balance of the sign-in reply, then the one read after each credit or debit
	const tokens = useTokenBalance(useLiveCredits(client, orgId, (user as { credits?: CreditBalance } | null)?.credits), orgId);
	// A first plan being bought from this box
	const checkout = usePlanCheckout();
	const covered = packs !== null || (!!checkout && !checkout.paid);

	// What the last purchase added, shown in the box for a moment
	const [added, setAdded] = useState<number | null>(null);
	useEffect(() => {
		if (added == null) return undefined;
		const timer = setTimeout(() => setAdded(null), ADDED_MS);
		return () => clearTimeout(timer);
	}, [added]);

	// A first plan's tokens come with Stripe's confirmation, soon after the checkout closes: said when they are here
	useEffect(() => {
		if (!checkout?.paid || checkout.orgId !== orgId || tokens <= checkout.tokens) return;
		setAdded(tokens - checkout.tokens);
		endPlanCheckout();
	}, [checkout, orgId, tokens]);

	/** Asks for the checkout of a first plan, whose tokens this box then shows. */
	const choosePlan = useCallback(() => {
		beginPlanCheckout(orgId, tokens);
		choosePlatformPlan();
	}, [orgId, tokens]);

	/** Opens the token purchase dialog with the platform app's packs. */
	const buyTokens = useCallback(async () => {
		if (!client) return;
		// These tokens say their own "added"; an earlier plan purchase must not count them as its own
		endPlanCheckout();
		const { plans, error } = await settleProductPrices(client.billing.getProductPrices(PLATFORM_APP_ID));
		if (error) ConnectionManager.getInstance().emit('shell:statusMessage', { message: error });
		else setPacks(plans as unknown as CheckoutPlan[]);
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
	return {
		plan,
		tokens,
		// The test the account pages use for an org admin (AccountView's isOrgAdmin)
		isAdmin: user.organization?.permissions?.includes('org.admin') ?? false,
		onChoosePlan: choosePlan,
		onOpenBilling: openBillingSettings,
		onBuyTokens: buyTokens,
		added,
		covered,
		// On the page, not in the box: the box's layer would trap the dialog under the Desktop
		dialog: packs && createPortal(<TopUpModal plans={packs} onPurchase={purchase} onPurchased={setAdded} onClose={() => setPacks(null)} />, document.body),
	};
}

/**
 * The org's plan and tokens, folded as the Desktop says. Draws nothing when
 * nobody is signed in or the server sells no plans.
 *
 * @param props - {@link PlanBoxProps}.
 * @returns The box, or null.
 */
export function PlanBox({ minimised = false, onMinimise, instant = false, foldRef }: PlanBoxProps): React.ReactElement | null {
	const user = useAuthUser();
	const state = usePlanState();
	injectPlanBoxStyles();

	// The fold and open morph is the stylesheet's; the ring's arrival is drawn here
	const boxRef = useRef<HTMLElement>(null);
	const poppedNow = useRef('');

	// The ring sweeps in once per balance. Held while the purchase dialog or the checkout covers the box: the new balance is
	// pushed before the charge answers, so the sweep would otherwise play unseen behind the dialog. It runs when that is gone.
	const allowance = state?.plan.allowance?.tokens ?? null;
	const sweepKey = state ? `${user?.userId ?? ''}|${user?.organization?.id ?? ''}|${state.tokens}|${ringPercent(state.tokens, allowance)}` : '';
	const covered = state?.covered ?? false;
	useEffect(() => (sweepKey && !covered && boxRef.current ? arrive(boxRef.current, sweepKey) : undefined), [sweepKey, covered]);

	if (!user || !state) return null;
	const { plan, tokens, isAdmin, onChoosePlan, onOpenBilling, onBuyTokens, added, dialog } = state;
	// The "!" pops in the first time it shows for this person and reason
	const alert = planAlert(holdsPlatformPlan(plan), plan.status, tokens, allowance);
	const popKey = `${user.userId}|${alert}`;
	const popAlert = !!alert && (!popped.has(popKey) || poppedNow.current === popKey);
	if (popAlert) {
		popped.add(popKey);
		poppedNow.current = popKey;
	}
	return (
		<>
			<PlanTokensCardView
				plan={plan}
				tokens={tokens}
				isAdmin={isAdmin}
				onChoosePlan={onChoosePlan}
				onOpenBilling={onOpenBilling}
				onBuyTokens={onBuyTokens}
				minimised={minimised}
				minimisable={!!onMinimise}
				onMinimise={onMinimise}
				popAlert={popAlert}
				instant={instant}
				added={added}
				boxRef={boxRef}
				foldRef={foldRef}
			/>
			{dialog}
		</>
	);
}

/**
 * The org's plan and tokens, for a host to place above its apps: always
 * open. Draws nothing when nobody is signed in or the server sells no plans.
 *
 * @returns The card, or null.
 */
export function PlanTokensCard(): React.ReactElement | null {
	return <PlanBox />;
}
