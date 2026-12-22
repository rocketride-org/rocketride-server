// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * CheckoutModal — host-agnostic Stripe Elements checkout.
 *
 * Two-step modal:
 *   1. **Plan picker** — delegates to the shared ``PlanPicker`` component.
 *   2. **Payment form** — Stripe Elements collects and confirms payment.
 *
 * All server communication flows through callback props — no SDK imports.
 */

import React, { useEffect, useState, useCallback, useMemo, useRef } from 'react';
// The /pure entry: the package's main one adds Stripe's script to the page on import, and every shell page loads this module.
import { loadStripe } from '@stripe/stripe-js/pure';
import type { PaymentWalletsOption } from '@stripe/stripe-js';
import { Elements, PaymentElement, useStripe, useElements } from '@stripe/react-stripe-js';
import { commonStyles } from '../../themes/styles';
import { PlanPicker, planAmount } from './PlanPicker';
import { grantSuccessLabel } from './successLabel';
import { postTrialPrice, trialDaysOf, trialSentence } from './trial';
import { Banner } from '../../components/banner/Banner';
import type { CheckoutModalProps, CheckoutPlan, PromoValidation } from './types';
import { useShellLook } from '../../components/workspace/WorkspaceContext';
import { injectCheckoutStyles, lookClass } from './checkoutStyles';

// =============================================================================
// PROMO HELPERS
// =============================================================================

/**
 * First-invoice cents for a plan after applying a validated discount code.
 *
 * Prefers the server-computed `discountedAmountCents` (returned when the code
 * was validated against this plan's price) so the displayed amount always
 * matches the backend; local math is the fallback when the code was validated
 * without a plan selected.
 */
function discountedCents(plan: CheckoutPlan, promo: PromoValidation): number {
	if (typeof promo.discountedAmountCents === 'number') {
		return Math.max(0, promo.discountedAmountCents);
	}
	const cents = plan.amountCents || 0;
	if (promo.percentOff) return Math.max(0, Math.round(cents * (1 - promo.percentOff / 100)));
	if (promo.amountOffCents) return Math.max(0, cents - promo.amountOffCents);
	return cents;
}

/** Format cents as a display price string (e.g. 2175 → "$21.75"). */
function formatCents(cents: number, currency?: string | null): string {
	const symbol = currency?.toUpperCase() === 'EUR' ? '€' : '$';
	const amount = cents / 100;
	return amount === Math.floor(amount) ? `${symbol}${amount}` : `${symbol}${amount.toFixed(2)}`;
}

/** Short interval suffix for a plan ("/mo", "/yr", or ""). */
function intervalSuffix(plan: CheckoutPlan): string {
	return plan.interval === 'month' ? '/mo' : plan.interval === 'year' ? '/yr' : '';
}

/** Format a credits grant for display (e.g. {tokens: 10000} → "10,000 tokens"). */
function formatCredits(credits: Record<string, number>): string {
	return Object.entries(credits)
		.map(([resource, amount]) => `${amount.toLocaleString()} ${resource}`)
		.join(', ');
}

// =============================================================================
// PAYMENT FORM (inner — needs Stripe context from <Elements>)
// =============================================================================

/** @internal */
interface PaymentFormProps {
	plan: CheckoutPlan;
	subscriptionId: string;
	/** Validated discount code applied to this checkout, if any. */
	promo?: PromoValidation | null;
	onConfirmPending: (subscriptionId: string, priceId: string) => Promise<void>;
	onSuccess: () => void;
	onError: (msg: string) => void;
	onBack: () => void;
	/**
	 * What the client secret belongs to: a PaymentIntent (a paid start) or a
	 * SetupIntent (a trial: the card is saved, nothing is charged yet).
	 */
	intentType: 'payment' | 'setup';
	/** The trial length in days; 0 when the plan starts paid. */
	trialDays: number;
}

/**
 * Stripe Elements payment form shown after the user has selected a plan.
 * Must be rendered inside an ``<Elements>`` provider with a valid ``clientSecret``.
 */
const PaymentForm: React.FC<PaymentFormProps> = ({ plan, subscriptionId, promo, onConfirmPending, onSuccess, onError, onBack, intentType, trialDays }) => {
	const stripe = useStripe();
	const elements = useElements();
	const [submitting, setSubmitting] = useState(false);

	/** Confirms the Stripe payment, then notifies the server. */
	const handleSubmit = useCallback(
		async (e: React.FormEvent) => {
			e.preventDefault();
			if (!stripe || !elements) return;

			setSubmitting(true);
			try {
				// Step 1: Confirm with Stripe. A trial hands back a SetupIntent
				// secret (the card is saved, nothing is charged), and a payment
				// confirm would be refused for it; a paid start confirms the payment.
				const confirmArgs = { elements, confirmParams: { return_url: window.location.origin }, redirect: 'if_required' as const };
				const { error } = intentType === 'setup' ? await stripe.confirmSetup(confirmArgs) : await stripe.confirmPayment(confirmArgs);

				if (error) {
					onError(error.message ?? 'Payment failed. Please try again.');
					return;
				}

				// Step 2: Notify server — writes 'incomplete', webhook flips to 'active'
				try {
					await onConfirmPending(subscriptionId, plan.stripePriceId);
				} catch {
					// Non-fatal — the webhook will still update the DB
				}

				// Step 3: Close the modal
				onSuccess();
			} catch (err: any) {
				onError(err.message ?? 'An unexpected error occurred.');
			} finally {
				setSubmitting(false);
			}
		},
		[stripe, elements, subscriptionId, plan, intentType, onConfirmPending, onSuccess, onError]
	);

	// A trial charges nothing today: the form says what it costs after, and when.
	const isTrial = intentType === 'setup' && trialDays > 0;

	// Discounted first-payment display when a discount code is applied
	const discounted = promo ? discountedCents(plan, promo) : null;
	const payLabel = discounted !== null ? formatCents(discounted, plan.currency) : planAmount(plan);
	// The trial notice states the price the code leaves after the trial; a code that lowers nothing (a grant) leaves the list price.
	const afterTrial = postTrialPrice(`${planAmount(plan)}${intervalSuffix(plan)}`, discounted !== null && discounted < (plan.amountCents || 0) ? `${payLabel}${intervalSuffix(plan)}` : null, promo?.duration);

	// Stripe accepts `wallets.link: 'never'` at runtime, but stripe-js@5's
	// PaymentWalletsOption omits the `link` key — widen the local option type
	// (intersection stays assignable to PaymentWalletsOption) instead of casting.
	const walletsOption: PaymentWalletsOption & { link?: 'auto' | 'never' } = { link: 'never' };

	return (
		<>
			<button type="button" className="rr-co-back" onClick={onBack}>&#8592; Change plan</button>

			{/* Plan recap bar (struck-through list price when discounted) */}
			<div className="rr-co-recap">
				<span className="rr-co-recap-name">
					{plan.nickname}
					{promo?.code && <span className="rr-co-recap-code"> &middot; {promo.code} applied</span>}
				</span>
				<span className="rr-co-recap-amount">
					{discounted !== null ? (
						<>
							<span className="rr-co-strike">{planAmount(plan)}</span>
							<span className="rr-co-now">{payLabel}{intervalSuffix(plan)}</span>
						</>
					) : (
						planAmount(plan)
					)}
				</span>
			</div>

			{/* The trial, plainly: how long it is free, the price after, the card, the way out */}
			{isTrial && (
				<div className="rr-co-trial">
					<Banner variant="info">{trialSentence(trialDays, afterTrial)}.</Banner>
				</div>
			)}

			<form onSubmit={handleSubmit}>
				<PaymentElement options={{ wallets: walletsOption }} />
				<button type="submit" disabled={!stripe || submitting} className="rr-co-go is-pay">
					{submitting ? 'Processing\u2026' : isTrial ? `Start ${trialDays}-day free trial` : `Subscribe: ${payLabel}`}
				</button>
			</form>

			{/* One-off discounts revert to the list price on renewal */}
			{promo?.duration === 'once' && (
				<p className="rr-co-renew">Renews at {planAmount(plan)}{intervalSuffix(plan)}.</p>
			)}
		</>
	);
};

// =============================================================================
// CHECKOUT MODAL
// =============================================================================

/**
 * Two-step checkout modal: PlanPicker (step 1) then Stripe Elements (step 2).
 *
 * All server communication is via callback props — no SDK imports.
 */
export const CheckoutModal: React.FC<CheckoutModalProps> = ({
	appName,
	appDescription,
	team,
	appId,
	stripePublishableKey,
	preselectedPlan,
	preselectedPromo,
	onFetchPlans,
	onCreateCheckout,
	onConfirmPending,
	onValidatePromoCode,
	onRedeemPromoCode,
	onSuccess,
	onClose,
	onActionClick,
}) => {
	// Initialise Stripe lazily
	const [stripePromise] = useState(() => loadStripe(stripePublishableKey));

	// ── State ────────────────────────────────────────────────────────────
	const [plans, setPlans] = useState<CheckoutPlan[]>([]);
	const [plansLoading, setPlansLoading] = useState(true);
	// Seed the selection from a preselected plan so the payment step can render
	// its recap immediately (and the picker is skipped — see the auto-advance
	// effect below).
	const [selectedPlan, setSelectedPlan] = useState<CheckoutPlan | null>(preselectedPlan ?? null);

	const [clientSecret, setClientSecret] = useState<string | null>(null);
	const [subscriptionId, setSubscriptionId] = useState<string>('');
	// What the secret belongs to (a trial hands back a SetupIntent), and the trial's length.
	const [intent, setIntent] = useState<{ type: 'payment' | 'setup'; trialDays: number }>({ type: 'payment', trialDays: 0 });
	const [loadingSecret, setLoadingSecret] = useState(false);
	const [error, setError] = useState<string | null>(null);

	// ── Promo code state ─────────────────────────────────────────────────
	const promoEnabled = Boolean(onValidatePromoCode);
	const [promoInput, setPromoInput] = useState('');
	const [appliedPromo, setAppliedPromo] = useState<PromoValidation | null>(preselectedPromo ?? null);
	const [promoBusy, setPromoBusy] = useState(false);
	const [promoError, setPromoError] = useState<string | null>(null);
	// Set after a grant/hackathon code redeems — renders the success block
	const [grantResult, setGrantResult] = useState<{
		code: string;
		credits: Record<string, number>;
		mode: 'subscribed' | 'credits_only';
	} | null>(null);

	// ── Fetch plans on mount ─────────────────────────────────────────────
	useEffect(() => {
		onFetchPlans()
			.then((fetched) => {
				// Filter out top-up packs (handled by the TopUpModal) and hidden
				// promo-base plans (only reachable via promo-code redemption)
				const subscriptionPlans = fetched.filter(
					(p) => p.metadata?.kind !== 'topup' && p.metadata?.kind !== 'promo_base' && p.isActive !== false,
				);
				setPlans(subscriptionPlans);
				// Default selection (lowest-order billable plan at the visible
				// interval -- i.e. Starter) is driven by PlanPicker via
				// ``autoSelectDefault`` so the selection always matches the
				// interval that is actually shown.
			})
			.catch((err) => setError(err.message ?? 'Failed to load subscription plans.'))
			.finally(() => setPlansLoading(false));
	}, [onFetchPlans]);

	/** Creates a Stripe subscription and advances to payment. */
	const handleContinue = useCallback(async () => {
		// promoBusy guard: never start checkout while a just-entered code is
		// still validating/redeeming — it would silently drop the promo.
		if (!selectedPlan || selectedPlan.metadata?.action || promoBusy) return;

		setLoadingSecret(true);
		setError(null);
		try {
			const res = await onCreateCheckout(selectedPlan.stripePriceId, appliedPromo?.code);
			if (res.clientSecret === null) {
				// $0 first invoice (100%-off code) — the subscription is already
				// active; never mount Elements. Best-effort pending write, then done.
				try {
					await onConfirmPending(res.subscriptionId, selectedPlan.stripePriceId);
				} catch {
					// Non-fatal — the webhook will still update the DB
				}
				onSuccess();
				return;
			}
			// Set with the secret, so the form never confirms a secret as the wrong kind.
			setIntent({ type: res.intentType === 'setup' ? 'setup' : 'payment', trialDays: trialDaysOf(res.trialDays) });
			setClientSecret(res.clientSecret);
			setSubscriptionId(res.subscriptionId);
		} catch (err: any) {
			setError(err.message ?? 'Failed to start checkout. Please try again.');
		} finally {
			setLoadingSecret(false);
		}
	}, [selectedPlan, appliedPromo, promoBusy, onCreateCheckout, onConfirmPending, onSuccess]);

	/** Resets back to the plan picker. */
	const handleBack = useCallback(() => {
		setClientSecret(null);
		setError(null);
	}, []);

	/**
	 * Validates the entered promo code. Grant/hackathon codes redeem
	 * immediately (no plan or payment involved); discount codes stay
	 * applied and flow into checkout via handleContinue.
	 */
	const handleApplyPromo = useCallback(async () => {
		if (!onValidatePromoCode) return;
		const code = promoInput.trim();
		if (!code) return;

		setPromoBusy(true);
		setPromoError(null);
		try {
			const validation = await onValidatePromoCode(code, selectedPlan?.stripePriceId);
			if (!validation.valid) {
				setPromoError(validation.reason ?? 'This code is not valid or has expired.');
				return;
			}
			if (validation.appId && onRedeemPromoCode) {
				// Grant/hackathon code (identified by its target app) — redeem
				// right away, skip plan + payment. Credits are optional: a
				// 0-token code just activates the plan.
				const redemption = await onRedeemPromoCode(code);
				setGrantResult({
					code: validation.code ?? code.toUpperCase(),
					credits: redemption.credits ?? {},
					mode: redemption.mode,
				});
				return;
			}
			// Preserve the entered code if validation omits the canonical one —
			// handleContinue sends appliedPromo.code to the server.
			setAppliedPromo({ ...validation, code: validation.code ?? code.toUpperCase() });
		} catch (err: any) {
			setPromoError(err?.message ?? 'Could not apply this code. Please try again.');
		} finally {
			setPromoBusy(false);
		}
	}, [promoInput, selectedPlan, onValidatePromoCode, onRedeemPromoCode]);

	/** Clears the applied discount code. */
	const handleRemovePromo = useCallback(() => {
		setAppliedPromo(null);
		setPromoInput('');
		setPromoError(null);
	}, []);

	/**
	 * Plan selection wrapper: an applied discount was validated against the
	 * previously selected plan's price, so switching plans clears it — the
	 * user re-applies the code and gets amounts for the new plan.
	 */
	const handleSelectPlan = useCallback((plan: CheckoutPlan | null) => {
		setSelectedPlan(plan);
		if (appliedPromo) {
			setAppliedPromo(null);
			setPromoError(null);
		}
	}, [appliedPromo]);

	// When a plan is preselected (web pricing page), skip the picker entirely:
	// create the subscription immediately so the user lands on the payment step.
	// At mount ``plans`` is still empty, so the PlanPicker cannot re-select a
	// default over our seeded selection before this fires. Runs once.
	const autoStartedRef = useRef(false);
	useEffect(() => {
		if (!preselectedPlan || autoStartedRef.current) return;
		if (!clientSecret && !loadingSecret) {
			autoStartedRef.current = true;
			void handleContinue();
		}
	}, [preselectedPlan, clientSecret, loadingSecret, handleContinue]);



	// ── Render ───────────────────────────────────────────────────────────
	// The active app picks the look, as it does for Settings
	const desk = useShellLook() === 'desktop';

	// Stripe Elements appearance: the card form takes the look's primary colour
	const appearance = useMemo(() => {
		const root = getComputedStyle(document.documentElement);
		const resolve = (v: string, fb: string) => root.getPropertyValue(v).trim() || fb;
		return {
			theme: 'stripe' as const,
			variables: {
				colorPrimary: desk ? resolve('--rr-text-primary', '#0a0a0a') : resolve('--rr-brand', '#f7901f'),
				colorBackground: resolve('--rr-bg-paper', '#ffffff'),
				colorText: resolve('--rr-text-primary', '#111'),
				colorDanger: '#dc2626',
				fontFamily: 'var(--rr-font-family, system-ui, sans-serif)',
				borderRadius: '8px',
			},
		};
	}, [desk]);
	injectCheckoutStyles();
	return (
		/* Backdrop is inert: dismissal is deliberate-only (close button) per the
		   2026-07-08 design decision — clicking outside must NOT close. */
		<div className={lookClass(desk, 'rr-co-scrim')} style={commonStyles.modalOverlay} data-rr-look={desk ? 'desktop' : 'vscode'}>
			<div className="rr-co-modal">
				<button type="button" className="rr-co-x" onClick={onClose} aria-label="Close">&times;</button>

				{/* Header banner */}
				<div className="rr-co-head">
					<h2 className="rr-co-name">{appName}</h2>
					{appDescription && <p className="rr-co-desc">{appDescription}</p>}
					{team && <p className="rr-co-desc">Then it goes on the Desktops of {team}.</p>}
				</div>

				{/* Body */}
				<div className="rr-co-body">
					{error && <p className="rr-co-error">{error}</p>}

					{grantResult ? (
						/* Grant/hackathon code redeemed — no plan, no payment */
						<div className="rr-co-done">
							<div className="rr-co-done-mark">{'✓'}</div>
							<h3 className="rr-co-done-title">
								{grantResult.mode === 'subscribed'
									? 'No payment required. Your plan is active.'
									: 'Code redeemed.'}
							</h3>
							<p className="rr-co-done-text">
								{Object.keys(grantResult.credits).length > 0 && (
									<>
										<span className="rr-co-done-credits">{formatCredits(grantResult.credits)}</span> added to your organization.
										<br />
									</>
								)}
								Code <b>{grantResult.code}</b>
							</p>
							<button type="button" className="rr-co-go is-pay" onClick={onSuccess}>{grantSuccessLabel(appName, appId)}</button>
						</div>

					) : clientSecret && selectedPlan ? (
						/* Step 2: payment form */
						<Elements stripe={stripePromise} options={{ clientSecret, appearance }}>
							<PaymentForm
								plan={selectedPlan}
								subscriptionId={subscriptionId}
								promo={appliedPromo}
								onConfirmPending={onConfirmPending}
								onSuccess={onSuccess}
								onError={setError}
								onBack={handleBack}
								intentType={intent.type}
								trialDays={intent.trialDays}
							/>
						</Elements>

					) : loadingSecret ? (
						<p className="rr-co-status">Preparing checkout&hellip;</p>

					) : (
						/* Step 1: plan picker (+ promo code box when the host wires it) */
						<PlanPicker
							plans={plans}
							loading={plansLoading}
							selectedPlan={selectedPlan}
							onSelectPlan={handleSelectPlan}
							onActionClick={onActionClick}
							autoSelectDefault
							footer={
								<>
									{promoEnabled && (appliedPromo ? (
										<div className="rr-co-applied">
											<span className="rr-co-applied-code">{appliedPromo.code}</span>
											<span className="rr-co-applied-desc">
												{appliedPromo.description}
												{selectedPlan && (
													<>
														{' · '}
														<b>
															{formatCents(discountedCents(selectedPlan, appliedPromo), selectedPlan.currency)}{intervalSuffix(selectedPlan)}
														</b>
														{appliedPromo.duration !== 'forever' && `, then ${planAmount(selectedPlan)}${intervalSuffix(selectedPlan)}`}
													</>
												)}
											</span>
											<button type="button" className="rr-co-remove" onClick={handleRemovePromo}>Remove</button>
										</div>
									) : (
										<>
											<div className="rr-co-promo">
												<span className="rr-co-promo-label">Promo Code</span>
												<input
													className="rr-co-promo-input"
													value={promoInput}
													placeholder="Enter code"
													onChange={(e) => { setPromoInput(e.target.value); setPromoError(null); }}
													onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229) { e.preventDefault(); void handleApplyPromo(); } }}
													disabled={promoBusy}
													aria-label="Promo code"
												/>
												<button
													type="button"
													className="rr-co-apply"
													disabled={promoBusy || !promoInput.trim()}
													onClick={() => void handleApplyPromo()}
												>
													{promoBusy ? 'Applying…' : 'Apply'}
												</button>
											</div>
											{promoError && <p className="rr-co-promo-error">{promoError}</p>}
										</>
									))}
									<button
										type="button"
										className="rr-co-go"
										disabled={!selectedPlan || !!selectedPlan.metadata?.action || promoBusy}
										onClick={handleContinue}
									>
										Continue
									</button>
								</>
							}
						/>
					)}
				</div>
			</div>
		</div>
	);
};
