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
 * minimise the box to its ring and open it again; the choice lasts for
 * the browser session (`usePlanBoxMinimised`). A server that sells no plans
 * (open source) sends no platformPlan with its sign-in reply, and the card
 * draws nothing there; nor while the server could not read the org's plan
 * (`shownPlan`).
 *
 * Two parts: `PlanTokensCardView` is props in, callbacks out (what the tests
 * draw), and `PlanTokensCard` reads the signed-in user and wires the shell's
 * events to the view.
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ConnectionManager } from '../../../connection/connection';
import { useShellConnection } from '../../../connection/ConnectionContext';
import { Minus } from 'lucide-react';
import { useAuthUser } from '../../../hooks/useAuthUser';
import { formatCount, TOKEN_RESOURCE } from '../../account/components/billingReads';
import { isMinimised, MINIMISED_BELOW } from '../../desktop/planLayout';
import { alertWords, allowanceCaption, PLAN_ACTION_LABEL, planActions, planAlert, planName, planSummary, ringPercent } from '../planBox';
import type { PlanAction } from '../planBox';
import { usePlanBoxMinimised } from '../usePlanBoxMinimised';
import { holdsPlatformPlan, PLATFORM_APP_ID, PLATFORM_APP_NAME, shownPlan } from '../platform';
import type { PlatformPlan } from '../platform';
import type { CreditBalance } from '../types';
import type { CheckoutPlan } from '../../checkout';
import { purchaseTopupPack } from '../topupPurchase';
import { PlanRing } from './PlanRing';
import { injectPlanBoxStyles, PB } from './planBoxStyles';
import { TopUpModal } from './TopUpModal';

// =============================================================================
// TEXT
// =============================================================================

/** What a paid plan is for, said to an admin of an org on the Free plan. */
export const NO_PLAN_SENTENCE = 'A paid plan adds tokens every month and unlocks the developer tools.';

/** The Settings section the Manage plan button opens: SettingsProvider's Billing entry. */
export const BILLING_SECTION_ID = 'account:billing';

/** The word and the badge's tone for a held plan that is not plainly active. */
const STATUS_WORDS: Record<string, { word: string; tone: string }> = {
	trialing: { word: 'Trial', tone: PB.info },
	past_due: { word: 'Payment past due', tone: PB.warning },
};

/** The box's element id, which its fold button controls. */
const BOX_ID = 'rr-plan-box';

// =============================================================================
// READS
// =============================================================================

/** The last token balance a reply carried for each org. */
const lastTokens = new Map<string, number>();

/**
 * The org's token balance: the net balance of the token resource. An org's
 * balance, once on record, stays on record, so a later reply without it is
 * one whose wallet could not be read (the server still answers the sign-in):
 * the last balance the org's replies carried stands.
 *
 * @param credits - The sign-in reply's credits, when it carries them.
 * @param orgId - The org the reply is for.
 * @returns The balance; the last one known, or 0, when the reply carries none; below 0 when the org owes tokens.
 */
export function tokenBalance(credits: CreditBalance | null | undefined, orgId = ''): number {
	const tokens = credits?.balances?.[TOKEN_RESOURCE];
	if (typeof tokens !== 'number') return lastTokens.get(orgId) ?? 0;
	lastTokens.set(orgId, tokens);
	return tokens;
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
	/** Takes the box's element, for its motion. */
	boxRef?: React.Ref<HTMLElement>;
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
export function PlanTokensCardView({ plan, tokens, isAdmin, onChoosePlan, onOpenBilling, onBuyTokens, minimised = false, minimisable = false, onMinimise, popAlert = false, instant = false, boxRef }: PlanTokensCardViewProps): React.ReactElement {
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
	const leftWords = `${formatCount(Math.max(0, tokens))} tokens left${allowance ? ` of ${formatCount(allowance)}` : ''}`;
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
							</div>
						</div>
					</div>
				</div>
				{minimisable && (
					<button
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
						<span>{leftWords}</span>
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

/** The balances whose ring has swept in, and when, so a redraw (or a move of the box) does not sweep again. */
let swept = { key: '', at: 0 };

/** The alerts whose "!" has popped in, per person and reason. */
const popped = new Set<string>();

/** When the person last pressed the fold button (ms since the epoch), so focus can follow the box to a new place. */
let pressedAt = 0;

/** How long after a press a box drawn anew takes the focus, in ms. */
const PRESS_FOCUS_MS = 1000;

/** How long the ring's arrival takes, in ms. */
const ARRIVE_MS = 700;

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
	const plan = shownPlan(user?.platformPlan);
	const orgId = user?.organization?.id ?? '';
	const held = holdsPlatformPlan(plan);
	injectPlanBoxStyles();

	// Where the box moves to another place on the page as it folds (a narrow
	// window), it is drawn anew there; focus follows to its fold button when
	// the person did it (the press is kept outside this drawing of the box)
	const onMinimise = useCallback(
		(next: boolean) => {
			pressedAt = Date.now();
			setMinimised(next);
		},
		[setMinimised]
	);
	useEffect(() => {
		if (Date.now() - pressedAt > PRESS_FOCUS_MS) return;
		pressedAt = 0;
		const tick = setTimeout(() => {
			const fold = document.querySelector<HTMLElement>('[data-rr-plan-fold]');
			if (fold && document.activeElement !== fold) fold.focus();
		}, 0);
		return () => clearTimeout(tick);
	}, [minimised]);

	// The fold and open morph is the stylesheet's; the ring's arrival is drawn here
	const boxRef = useRef<HTMLElement>(null);
	const poppedNow = useRef('');
	// A fold or open the window's width made (no choice this session, the window crossed the default's edge)
	// happens at once; the next one the person makes moves again. Only a press records a choice, so a change
	// with the same choice is the width's. The flag holds until a frame has drawn the new state, then goes.
	const shown = useRef({ minimised, pref: minimisedPref, instant: false });
	if (shown.current.minimised !== minimised) shown.current = { minimised, pref: minimisedPref, instant: shown.current.pref === minimisedPref };
	else shown.current.pref = minimisedPref;
	const [, redraw] = useState(0);
	useEffect(() => {
		if (!shown.current.instant || typeof requestAnimationFrame !== 'function') return;
		let next = 0;
		const first = requestAnimationFrame(() => {
			next = requestAnimationFrame(() => {
				shown.current.instant = false;
				redraw((n) => n + 1);
			});
		});
		return () => {
			cancelAnimationFrame(first);
			cancelAnimationFrame(next);
		};
	}, [minimised]);

	// The ring sweeps in once per balance
	const tokens = tokenBalance((user as { credits?: CreditBalance } | null)?.credits, orgId);
	const sweepKey = `${user?.userId ?? ''}|${orgId}|${tokens}|${ringPercent(tokens, plan?.allowance?.tokens ?? null)}`;
	const hasPlan = !!plan;
	useEffect(() => (hasPlan && boxRef.current ? arrive(boxRef.current, sweepKey) : undefined), [sweepKey, hasPlan]);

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
	// The "!" pops in the first time it shows for this person and reason
	const alert = planAlert(held, plan.status, tokens, plan.allowance?.tokens ?? null);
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
				onChoosePlan={choosePlatformPlan}
				onOpenBilling={openBillingSettings}
				onBuyTokens={buyTokens}
				minimised={minimised}
				minimisable={minimisable}
				onMinimise={onMinimise}
				popAlert={popAlert}
				instant={shown.current.instant}
				boxRef={boxRef}
			/>
			{packs && <TopUpModal plans={packs} onPurchase={purchase} onClose={() => setPacks(null)} />}
		</>
	);
}
